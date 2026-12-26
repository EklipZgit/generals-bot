from __future__ import annotations

import typing
import heapq
from collections import deque
from dataclasses import dataclass, replace as _dc_replace

import logbook

import DebugHelper
import ExpandUtils
import Gather
from Gather.CpSatParameterConfigs import ALL_CONFIGS
from Gather.GatherCaptureGroupKnapsacker import (
    EnemyCoreSinkConfig,
    GenericTilePlanOption,
    GroupedKnapsackInput,
    GroupedKnapsackPreGroupInput,
    GroupedKnapsackPreGroupItem,
    PlanSolver,
    _get_tile_plan_option_objective_values,
    format_pre_group_input_for_test,
    solve_grouped_knapsack_pre_group_input,
    solve_grouped_knapsack_input,
    snap_to_core_meeting_turn,
    solve_tile_plan_options,
)
from Behavior.ArmyInterceptionModels import MIN_BLOCK_RESERVE_ARMY, InterceptionOptionInfo, ThreatBlockInfo
from BehaviorAlgorithms.Flow.FlowDirectionFinderABC import FlowDirectionFinderABC
from BehaviorAlgorithms.Flow.FlowGraphModels import FlowGraphMethod, IslandFlowNode, IslandMaxFlowGraph
from BehaviorAlgorithms.Flow.NetworkXFlowDirectionFinder import NetworkXFlowDirectionFinder
from BehaviorAlgorithms.Flow.PyMaxFlowDirectionFinder import PyMaxFlowDirectionFinder
from BehaviorAlgorithms.Flow.OrToolsFlowDirectionFinder import OrToolsFlowDirectionFinder
from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from BehaviorAlgorithms.FlowExpansionGatherCapturePlanConverter import (
    FlowExpansionBorderSplit,
    _orphan_baseline,
    _orphan_cost,
    _window_island_ids,
    flow_expansion_fog_allowance,
    find_flow_expansion_border_splits,
    find_flow_expansion_spines,
)
from BehaviorAlgorithms.FlowExpansionCaptureOptimizer import (
    FlowExpansionCapturePlan,
    FlowExpansionCaptureRoute,
    optimize_flow_expansion_capture,
    project_flow_expansion_moves_strict,
)
from BehaviorAlgorithms.FlowExpansionGatherOptimizer import (
    FlowExpansionGatherSchedule,
    order_flow_expansion_gathers,
    prune_flow_expansion_gathers,
)
from Models.GatherTreeNode import GatherTreeNode
from Models import Move
from BehaviorAlgorithms.IterativeExpansion import ArmyFlowExpanderLastRun, FlowExpansionPlanOptionCollection, ITERATIVE_EXPANSION_EN_CAP_VAL
from BehaviorAlgorithms.LaunchPlanOption import FogInterceptLaunchOption, LaunchPlanOption
from Interfaces import MapMatrixInterface, TilePlanInterface
from MapMatrix import MapMatrix
from Path import MoveListPath, Path
from PerformanceTimer import PerformanceTimer
from Strategy.CityContestationSafety import (
    PREDICTED_CITY_ARMY_RESERVE,
    get_predicted_city_army_reserve,
    get_safe_predicted_city_approaches,
    is_speculative_predicted_city,
    is_undiscovered_predicted_city,
)

OUTPUT_KNAPSACK_TEST_REPRO_LOGS = False
"""Set to true if you are debugging a problem where the correct options with the correct values are input into MKCP iterator, but the wrong results come out. Enable this and then add tests to UnitTests\\FlowExpansionSubtests\\test_FlowExpansion_GroupedKnapsack.py"""

SHOULD_LOG_DEBUG_BY_DEFAULT = False
"""Tests already override this, should never need to enable this these days."""

# CP-SAT solver configuration flags for performance testing
CP_SAT_CONFIG_NAME: str | None = 'aggressive_speed'
"""Set to a config name from CpSatParameterConfigs to use that CP-SAT configuration.
Options: 'baseline', 'time_limit_10ms', 'single_worker', 'linearization_none', 'balanced_performance', 'aggressive_speed'
If None, uses default CP-SAT settings."""

# Individual boolean flags for quick switching (mutually exclusive with CP_SAT_CONFIG_NAME)
CP_SAT_USE_BASELINE: bool = False
CP_SAT_USE_TIME_LIMIT_10MS: bool = False
CP_SAT_USE_SINGLE_WORKER: bool = False
CP_SAT_USE_LINEARIZATION_NONE: bool = False
CP_SAT_USE_BALANCED_PERFORMANCE: bool = False
CP_SAT_USE_AGGRESSIVE_SPEED: bool = False

# Tests/test_Expansion.py::ExpansionTests.test_should_solve_expansion_cpsat_knapsack_quickly:
# live xUwXxTT5O t200+ regressed to ~0.2s CP-SAT solves because deep gather/capture
# prefix enumeration feeds ~750 options (~16K tile-mutex pairs) per turn vs the old
# ~150. Exact pruning (infeasible weight, duplicate footprints, subset dominance)
# only removes a fraction of genuinely pareto-diverse entries, so each MCKP group
# is additionally capped at this many survivors, keeping cheapest + top-objective +
# densest representation - the solver only ever picks one option per group anyway.
# Raise toward ~15 if plan quality visibly drops.
KNAPSACK_TILE_PLAN_OPTIONS_PER_GROUP_LIMIT: int = 7

# Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
# hard econ-per-turn floor for knapsack candidates. A plan that cannot beat
# 0.1 econ per queue turn (with a 1-turn floor so single-turn plans still need
# real value) can never be worth its queue slot, so it is rejected before the
# expensive recapture-penalty scan and never enters the solver feed.
MIN_KNAPSACK_VALUE_PER_TURN: float = 0.1

# Tests/test_Expansion.py::ExpansionTests.test_should_bound_expansion_turn_601_in_large_ffa
# + UnitTests/FlowExpansionSubtests/test_FlowExpansion_GreedyKnapsack.py:
# pre-knapsack selection for huge candidate sets. Past EXTREME_KNAPSACK_MIN_TURNS
# a single >SUPER_EXTREME_VALUE_PER_TURN candidate activates an exact pre-solve
# over every >EXTREME_VALUE_PER_TURN option plus the >EXTREME_VARIANT_MIN_VALUE_PER_TURN
# variants of represented groups; past GREEDY_CUTOFF_POINT with more than
# GREEDY_OPTION_COUNT_THRESHOLD candidates a density-ranked greedy fill commits
# compatible plans until the exact solve only sees <=GREEDY_CUTOFF_POINT turns.
EXTREME_KNAPSACK_MIN_TURNS: int = 20
SUPER_EXTREME_VALUE_PER_TURN: float = 3.0
EXTREME_VALUE_PER_TURN: float = 2.5
EXTREME_VARIANT_MIN_VALUE_PER_TURN: float = 2.1
GREEDY_OPTION_COUNT_THRESHOLD: int = 500
GREEDY_CUTOFF_POINT: int = 25


def _is_eligible_knapsack_option(turns: int, econ_value: float, budget: int) -> bool:
    return 0 <= turns <= budget and econ_value > MIN_KNAPSACK_VALUE_PER_TURN * max(1, turns)


def _get_cp_sat_config():
    """Resolve CP-SAT config from flags. Returns None if no config specified."""
    # Priority: individual boolean flags > CP_SAT_CONFIG_NAME
    if CP_SAT_USE_BASELINE:
        config_name = 'baseline'
    elif CP_SAT_USE_TIME_LIMIT_10MS:
        config_name = 'time_limit_10ms'
    elif CP_SAT_USE_SINGLE_WORKER:
        config_name = 'single_worker'
    elif CP_SAT_USE_LINEARIZATION_NONE:
        config_name = 'linearization_none'
    elif CP_SAT_USE_BALANCED_PERFORMANCE:
        config_name = 'balanced_performance'
    elif CP_SAT_USE_AGGRESSIVE_SPEED:
        config_name = 'aggressive_speed'
    else:
        config_name = CP_SAT_CONFIG_NAME

    if config_name is None:
        return None

    # Look up config by name from ALL_CONFIGS
    for config in ALL_CONFIGS:
        if config.name == config_name:
            return config

    logbook.warning(f'CP-SAT config "{config_name}" not found in ALL_CONFIGS, using default settings')
    return None


# NOTE THAT THE FLAGS BELOW GENERALLY DO NOTHING IF THE TESTS DO NOT ALREADY ALSO SET log_debug=True in the flow expander. All FlowExpansion test classes already do this in their setup though.
SHOULD_LOG_BORDER_PAIR_GATHER_SUPPORT = False
SHOULD_LOG_BORDER_PAIR_STREAM_DATA_VERBOSE = False
"""Whether to log FE_BORDER_PAIR_ACCEPTED friendly_id=19 target_id=34 gather_potential=10\r\nSTREAM_DATA bp=695@(18,13)->417@(18,12): econ_potential=42.3 cap_army=42 gather_turns=3 gather_army=1 friendly_stream=[695@(18,13)(1t 1a flow_from=['471@(17,13)']), 471@(17,13)(1t 1a flow_from=['481@(16,13)']), 481@(16,13)(1t 1a flow_from=['486@(16,14)']), 486@(16,14)(1t 2a flow_from=[])] target_stream=[417@(18,12)(1t), 662@(19,12)(1t), 657@(18,11)(1t), 656@(18,10)(1t), 655@(18,9)(1t), 661@(19,11)(1t), 408@(18,8)(1t), 410@(19,9)(1t), 650@(17,9)(1t), 646@(16,9)(1t), 645@(16,8)(1t), 644@(16,7)(1t), 407@(17,7)(1t), 636@(15,7)(1t), 628@(14,7)(1t), 620@(13,7)(1t), 612@(12,7)(1t), 602@(11,7)(1t), 603@(11,8)(1t), 596@(10,8)(1t), 589@(9,8)(1t), 590@(9,9)(1t), 411@(9,10)(1t), 580@(8,9)(1t), 567@(7,9)(1t), 553@(6,9)(1t), 554@(6,10)(1t), 568@(7,10)(1t), 555@(6,11)(1t), 556@(6,12)(1t), 570@(7,12)(1t), 557@(6,13)(1t), 422@(6,14)(1t), 453@(6,15)(1t), 678@(6,16)(1t), 452@(5,15)(1t)]"""
SHOULD_LOG_MKCP_ITEMS = False
"""Whether should log details of the MKCP iteration at all."""
SHOULD_LOG_ALL_MKCP_ITEMS_SUPER_VERBOSE = False
"""Use when you need to log the full set of MKCP items, and what groups they ended up in, not just what got pruned during the MKCP iterations."""
SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK = False
"""Use when debugging why the materialization of a good plan produced improper moves in the final move-set etc."""
SHOULD_LOG_UPSTREAM_PRIORITY_QUEUE_INTERNALS = False
"""Copious amounts of logs, enable when debugging why specific friendly tiles were routed to specific streams first."""

def set_all_debug_logging_on():
    global SHOULD_LOG_DEBUG_BY_DEFAULT
    global SHOULD_LOG_BORDER_PAIR_GATHER_SUPPORT
    global SHOULD_LOG_BORDER_PAIR_STREAM_DATA_VERBOSE
    global SHOULD_LOG_MKCP_ITEMS
    global SHOULD_LOG_ALL_MKCP_ITEMS_SUPER_VERBOSE
    global SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK
    global SHOULD_LOG_UPSTREAM_PRIORITY_QUEUE_INTERNALS

    SHOULD_LOG_DEBUG_BY_DEFAULT = True
    SHOULD_LOG_BORDER_PAIR_GATHER_SUPPORT = True
    SHOULD_LOG_BORDER_PAIR_STREAM_DATA_VERBOSE = True
    SHOULD_LOG_MKCP_ITEMS = True
    SHOULD_LOG_ALL_MKCP_ITEMS_SUPER_VERBOSE = True
    SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK = True
    SHOULD_LOG_UPSTREAM_PRIORITY_QUEUE_INTERNALS = True


DIAG_BORDER_PAIR_ANCHORS: set[str] = set()
DIAG_BORDER_PAIR_ISLAND_IDS: set[tuple[int, int]] = set()
DIAG_BORDER_PAIR_TILE_COORDS: set[tuple[int, int, int, int]] = set()

if typing.TYPE_CHECKING:
    from Algorithms import TileIsland
    from Algorithms import TileIslandBuilder
    from BoardAnalyzer import BoardAnalyzer
    from Interfaces import TileSet
    from base.client.map import MapBase
    from base.client.tile import Tile
    from Models import Move
    from Gather import GatherCapturePlan
    from ViewInfo import ViewInfo


class FlowBorderPairKey:
    """Key for identifying a specific friendly-target border pair"""
    __slots__ = (
        "friendly_island_id",
        "target_island_id",
        "_hash"
    )

    def __init__(self, friendly_island_id: int, target_island_id: int):
        self.friendly_island_id: int = friendly_island_id
        self.target_island_id: int = target_island_id
        # hash of ints are ints so dont construct tuples. Multiply by primes for good xor shit
        self._hash: int = (7 * self.friendly_island_id) ^ (37 * self.target_island_id)

    def __hash__(self) -> int:
        return self._hash

    def __eq__(self, other) -> bool:
        if not isinstance(other, FlowBorderPairKey):
            return False
        return (self.friendly_island_id == other.friendly_island_id and
                self.target_island_id == other.target_island_id)


@dataclass(slots=True)
class FlowStreamIslandContribution:
    """Lightweight metadata about one flow node's contribution to a stream"""
    island_id: int
    is_friendly: bool
    flow_node: IslandFlowNode
    tile_count: int
    army_amount: int
    marginal_flow: int
    sort_score: float
    is_crossing: bool  # True when friendly island is used as target-side crossing node
    downstream_econ_potential: float = 0.0
    downstream_enemy_tile_potential: int = 0
    downstream_enemy_city_potential: int = 0
    downstream_capture_army_potential: int = 0
    downstream_enemy_army_potential: int = 0


@dataclass(slots=True)
class TargetStreamNodePotential:
    """Cumulative trunk values bubbled through the flow graph for one island node.

    Computed once per flow graph by two O(V+E) passes (see
    ArmyFlowExpanderV2.pre_process_flow_stream_upstream_potentials and
    pre_process_flow_stream_downstream_potentials) rather than per border pair.

    'upstream' values accumulate the contributions of this node plus everything
    that flows INTO it (its gather sources, walking flow_from). 'downstream'
    values accumulate this node plus everything it flows INTO (its capture leaves,
    walking flow_to)."""
    gathered_upstream_army: int = 0
    gathered_upstream_tile_count: int = 0
    gathered_upstream_city_count: int = 0
    captured_upstream_target_army: int = 0
    captured_upstream_target_tile_count: int = 0
    captured_upstream_target_city_count: int = 0
    captured_upstream_neut_army: int = 0
    captured_upstream_neut_tile_count: int = 0
    captured_upstream_neut_city_count: int = 0
    captured_upstream_econ_value: float = 0.0

    gathered_downstream_army: int = 0
    gathered_downstream_tile_count: int = 0
    gathered_downstream_city_count: int = 0
    captured_downstream_target_army: int = 0
    captured_downstream_target_tile_count: int = 0
    captured_downstream_target_city_count: int = 0
    captured_downstream_neut_army: int = 0
    captured_downstream_neut_tile_count: int = 0
    captured_downstream_neut_city_count: int = 0
    captured_downstream_econ_value: float = 0.0


@dataclass(slots=True)
class FlowTurnsEntry:
    """Represents a specific turn-based flow expansion option"""
    turns: int
    required_army: int
    econ_value: float
    army_remaining: int
    gathered_army: int
    included_friendly_flow_nodes: tuple[IslandFlowNode, ...]
    included_target_flow_nodes: tuple[IslandFlowNode, ...]
    incomplete_friendly_island_id: int | None
    incomplete_friendly_tile_count: int
    incomplete_target_island_id: int | None
    incomplete_target_tile_count: int
    primary_army_source_island_id: int | None = None
    """For gather entries, the island contributing the most movable army on this gather path."""
    primary_army_source_spent: float = 0.0
    """Movable army contributed by primary_army_source_island_id on this gather path."""
    enemy_captures: int = 0
    """How many of this entry's capture-path turns capture enemy tiles; freed-turn pricing never taxes them."""


@dataclass(slots=True)
class ExternalPlanOption:
    """
    Wrapper for external plan options (intercepts, etc.) to participate in MKCP.
    These are not flow-based but need to be considered alongside flow options.
    """
    plan: TilePlanInterface  # TilePlanInterface (InterceptionOptionInfo, etc.)
    turns: int
    econ_value: float
    tile_set: frozenset[Tile]  # Set of tiles for conflict detection
    group_id: int  # Unique group ID for MKCP (mutually exclusive with other externals)


@dataclass(slots=True)
class EnrichedFlowTurnsEntry:
    """Represents a capture entry enriched with its minimum gather support"""
    capture_entry: FlowTurnsEntry
    gather_entry: FlowTurnsEntry
    gather_index: int
    turns: int
    combined_value_density: float
    attacks_enemy_core: bool = False
    core_surplus_army: int = 0
    core_meeting_turn: int = 0


@dataclass(slots=True)
class FlowRoutedSupportCandidate:
    """Friendly source island with flow routed directly into a downstream capture-path island."""
    source_node: IslandFlowNode
    gathered_army: int


@dataclass(slots=True)
class FlowArmyTurnsLookupTable:
    """Per border pair lookup table"""
    border_pair: FlowBorderPairKey
    capture_entries_by_turn: list[FlowTurnsEntry | None]
    gather_entries_by_turn: list[FlowTurnsEntry | None]
    best_capture_entries_prefix: list[FlowTurnsEntry | None]
    best_gather_entries_prefix: list[FlowTurnsEntry | None]
    enriched_capture_entries: list[EnrichedFlowTurnsEntry]


@dataclass(slots=True)
class FlowExpansionV2DebugSnapshot:
    """Optional debug snapshot for tests/debug"""
    graph_stats: dict
    num_border_pairs: int
    entries_generated_per_border_pair: dict
    overlap_warnings: list[str]
    pruned_vs_kept_choices: dict


def get_tile_army_mapmatrix(map: MapBase) -> MapMatrix:
    """
    Build a MapMatrix[int] where each entry is the current tile.army for that tile.
    Useful as a baseline army_override_matrix for ArmyFlowExpanderV2, allowing callers
    to override specific tiles (e.g. predicted fog armies) before passing it in.
    """
    matrix: MapMatrix = MapMatrix(map, 0)
    for tile in map.get_all_tiles():
        matrix.raw[tile.tile_index] = tile.army
    return matrix


def _contiguous_move_runs(moves: typing.Iterable[Move | None]) -> tuple[tuple[Move, ...], ...]:
    """Split a flat move list into actual contiguous runs.

    A run continues only while each move's source is the previous move's dest
    tile; any jump to a non-consecutive tile or no-op separator starts a new
    run, so genuinely disjoint gather/capture threads are never falsely joined
    into one segment.
    """
    runs: list[list[Move]] = []
    cur: list[Move] = []
    for m in moves:
        if m is None:
            if cur:
                runs.append(cur)
                cur = []
            continue
        if cur and m.source.tile_index != cur[-1].dest.tile_index:
            runs.append(cur)
            cur = []
        cur.append(m)
    if cur:
        runs.append(cur)
    return tuple(tuple(r) for r in runs)


class ArmyFlowExpanderV2:
    """
    V2 flow expansion implementation that eventually replaces ArmyFlowExpander.

    Design goals:
    - Reuse only trustworthy existing pieces
    - Separate preprocessing from optimization for testability
    - Preserve current output shape: FlowExpansionPlanOptionCollection with GatherCapturePlan instances
    """

    def __init__(self, map: MapBase, perf_timer: PerformanceTimer | None = None):
        self.map: MapBase = map
        self.perf_timer: PerformanceTimer = perf_timer
        if self.perf_timer is None:
            self.perf_timer = PerformanceTimer()
            self.perf_timer.begin_move(map.turn)

        self.team: int = map.team_ids_by_player_index[map.player_index]
        self.target_team: int = -1

        # Canonical camelCase names (match ArmyFlowExpander interface used by TestBase and BotExpansionOps)
        self.friendlyGeneral: Tile = map.generals[map.player_index]
        self.enemyGeneral: Tile | None = None
        self.island_builder: TileIslandBuilder | None = None

        # Configuration options
        self.method: FlowGraphMethod = FlowGraphMethod.OrToolsSimpleMinCost
        self.use_simple_flow_stream_maximization: bool = True
        self.plan_solver: PlanSolver = PlanSolver.CpSat
        self.log_debug: bool = SHOULD_LOG_DEBUG_BY_DEFAULT
        self.debug_render_capture_count_threshold: int = 10000
        """If there are more captures in any given plan option than this, then the option will be rendered inline as generated in a new debug viewer window."""
        self.use_debug_asserts: bool = DebugHelper.IS_DEBUGGING

        # Internal state
        self.flow_graph: IslandMaxFlowGraph | None = None
        self.last_run: ArmyFlowExpanderLastRun = ArmyFlowExpanderLastRun()
        self.last_lookup_tables: list | None = None
        self._networkx_finder: NetworkXFlowDirectionFinder | None = None  # Will be initialized when needed
        self._pymax_finder: PyMaxFlowDirectionFinder | None = None  # Will be initialized when needed
        self._ortools_finder: OrToolsFlowDirectionFinder | None = None  # Will be initialized when needed
        self.use_backpressure_from_enemy_general: bool = False
        self.live_render_invalid_flow_config = None
        self._target_crossable_cache: set[int] = set()  # Cache for target-crossable islands
        # Precomputed per-island trunk potentials (bubbled gather/capture values), see
        # pre_process_flow_stream_upstream_potentials / pre_process_flow_stream_downstream_potentials.
        # Cached per flow_graph so repeated _build_border_pair_stream_data calls reuse the single O(V+E) computation.
        self._flow_stream_node_potentials: dict[int, TargetStreamNodePotential] | None = None
        self._flow_stream_node_potentials_graph: IslandMaxFlowGraph | None = None
        # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget_continuous:
        # per-evaluation memoization for pure tile/island scoring reads. Lookup generation walks the
        # same islands once per border pair, so these avoid repeating identical matrix/tile-set scans
        # without carrying any decision state across turns or evaluations.
        self._island_econ_value_memo: dict[int, float] = {}
        self._island_army_memo: dict[int, int] = {}
        self._friendly_island_supply_army_memo: dict[int, int] = {}
        self._friendly_tile_gather_contribution_memo: dict[int, int] = {}
        self._friendly_island_gather_tile_contributions_memo: dict[int, tuple[tuple[Tile, int], ...]] = {}
        self._friendly_island_low_army_tile_count_memo: dict[int, int] = {}
        self._friendly_island_has_player_tile_memo: dict[tuple[int, int], bool] = {}
        self._hard_negative_tile_memo: dict[int, bool] = {}
        self._allow_neut_only_flow: bool = False
        self.bonus_capture_point_matrix: MapMatrixInterface[float] | None = None
        self.army_override_matrix: MapMatrixInterface[int] | None = None
        """If set, per-tile army amounts read from this matrix instead of tile.army during lookup table generation."""
        self.negative_tiles: TileSet | None = None
        self.offensive_micro_sources: frozenset[Tile] = frozenset()
        """Large friendly stacks reserved for same-turn offensive-micro options; always hard negatives."""
        self.threat_blocking_tiles: typing.Dict[Tile, ThreatBlockInfo] | None = None
        self.constrained_flow_paths: list[Path] | None = None
        self.enemy_attack_path_tiles: set[Tile] | None = None
        self.debug_fake_escape_usage_by_island: dict[int, int] = {}
        # Tests/test_Expansion.py::ExpansionTests.test_should_solve_expansion_cpsat_knapsack_quickly:
        # recorded so tests can assert the knapsack feed stayed small without
        # scraping logs (live xUwXxTT5O fed ~780 options into CP-SAT per turn).
        self.last_knapsack_options_before_prune: int = 0
        self.last_knapsack_options_after_prune: int = 0
        self.enemy_core_play_area: frozenset[Tile] | None = None
        """Enemy-half core play area for fog risk pricing; synced per get_expansion_options call."""
        self.enemy_core_sink: EnemyCoreSinkConfig | None = None
        # Per-island first-core-tile offset cache for _get_capture_entry_first_core_step;
       # cleared whenever the core play area is synced in get_expansion_options.
        self._island_first_core_offset: dict[int, int] = {}
        """Collective hard army sink config; synced per get_expansion_options call."""

    @property
    def flow_graph_data(self):
        """Exposes the flow graph data from the active flow direction finder for rendering purposes."""
        if self.method == FlowGraphMethod.OrToolsSimpleMinCost and self._ortools_finder is not None:
            return self._ortools_finder.ortools_graph_data
        return None

    def reset_for_turn(
            self,
            map: MapBase,
            perf_timer: PerformanceTimer | None = None,
    ) -> None:
        self.map = map
        if perf_timer is not None:
            self.perf_timer = perf_timer

        self.team = map.team_ids_by_player_index[map.player_index]
        self.friendlyGeneral = map.generals[map.player_index]
        self.flow_graph = None
        self.last_run = ArmyFlowExpanderLastRun()
        self.last_lookup_tables = None
        self.island_builder = None
        self.enemyGeneral = None
        self.target_team = -1
        self._target_crossable_cache = set()
        self._flow_stream_node_potentials = None
        self._flow_stream_node_potentials_graph = None
        self._island_econ_value_memo = {}
        self._island_army_memo = {}
        self._friendly_island_supply_army_memo = {}
        self._friendly_tile_gather_contribution_memo = {}
        self._friendly_island_gather_tile_contributions_memo = {}
        self._friendly_island_low_army_tile_count_memo = {}
        self._friendly_island_has_player_tile_memo = {}
        self._hard_negative_tile_memo = {}
        self.bonus_capture_point_matrix = None
        self.army_override_matrix = None
        self.negative_tiles = None
        self.offensive_micro_sources = frozenset()
        self.threat_blocking_tiles = None
        self.constrained_flow_paths = None
        self.enemy_attack_path_tiles = None
        self.debug_fake_escape_usage_by_island = {}

        if self._networkx_finder is not None:
            self._networkx_finder.map = map
            self._networkx_finder.perf_timer = self.perf_timer
            self._networkx_finder.log_debug = self.log_debug
            self._networkx_finder.friendly_general = self.friendlyGeneral
            self._networkx_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
            self._networkx_finder.intergeneral_analysis = None
            self._networkx_finder.invalidate_cache()

        if self._pymax_finder is not None:
            self._pymax_finder.map = map
            self._pymax_finder.perf_timer = self.perf_timer
            self._pymax_finder.log_debug = self.log_debug
            self._pymax_finder.friendly_general = self.friendlyGeneral
            self._pymax_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
            self._pymax_finder._intergeneral_analysis = None
            if self._pymax_finder._nx_finder is not None:
                self._pymax_finder._nx_finder.map = map
                self._pymax_finder._nx_finder.perf_timer = self.perf_timer
                self._pymax_finder._nx_finder.log_debug = self.log_debug
                self._pymax_finder._nx_finder.friendly_general = self.friendlyGeneral
                self._pymax_finder._nx_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
                self._pymax_finder._nx_finder.intergeneral_analysis = None
            self._pymax_finder.invalidate_cache()

        if self._ortools_finder is not None:
            self._ortools_finder.map = map
            self._ortools_finder.perf_timer = self.perf_timer
            self._ortools_finder.log_debug = self.log_debug
            self._ortools_finder.friendly_general = self.friendlyGeneral
            self._ortools_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
            self._ortools_finder.army_override_matrix = None
            self._ortools_finder.negative_tiles = None
            self._ortools_finder.threat_blocking_tiles = None
            self._ortools_finder.constrained_flow_paths = None
            self._ortools_finder._intergeneral_analysis = None
            if self._ortools_finder._nx_finder is not None:
                self._ortools_finder._nx_finder.map = map
                self._ortools_finder._nx_finder.perf_timer = self.perf_timer
                self._ortools_finder._nx_finder.log_debug = self.log_debug
                self._ortools_finder._nx_finder.friendly_general = self.friendlyGeneral
                self._ortools_finder._nx_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
                self._ortools_finder._nx_finder.intergeneral_analysis = None
            self._ortools_finder.invalidate_cache()

    def get_expansion_options(
            self,
            islands: TileIslandBuilder,
            asPlayer: int,
            targetPlayer: int,
            turns: int,
            boardAnalysis: BoardAnalyzer,
            territoryMap: MapMatrixInterface[int],
            negativeTiles: TileSet | None = None,
            leafMoves: typing.Union[None, typing.List[Move]] = None,
            viewInfo: ViewInfo = None,
            bonusCapturePointMatrix: MapMatrixInterface[float] | None = None,
            perfTimer: PerformanceTimer | None = None,
            cutoffTime: float | None = None,
            additional_options: typing.List[typing.Any] | None = None,
            army_override_matrix: MapMatrixInterface[int] | None = None,
            threatBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None = None,
            constrainedFlowPaths: list[Path] | None = None,
            enemyAttackPathTiles: set[Tile] | None = None,
            offensive_micro_sources: frozenset[Tile] = frozenset(),
            enemy_core_play_area: frozenset[Tile] | None = None,
            enemy_core_sink: EnemyCoreSinkConfig | None = None,
    ) -> FlowExpansionPlanOptionCollection:
        """
        Main entry point - returns expansion options compatible with existing interface.

        This is the V2 implementation following the FlowExpansion.md plan.
        """
        # Sync caller-supplied player context and timer into our state
        if perfTimer is not None:
            self.perf_timer = perfTimer
        self.enemy_core_play_area = enemy_core_play_area
        self.enemy_core_sink = enemy_core_sink
        self._island_first_core_offset = {}
        self.target_team = self.map.team_ids_by_player_index[targetPlayer]
        if self.enemyGeneral is None:
            self.enemyGeneral = self.map.generals[targetPlayer]
        self.island_builder = islands
        if self._networkx_finder is not None:
            self._networkx_finder.perf_timer = self.perf_timer
            self._networkx_finder.log_debug = self.log_debug
            self._networkx_finder.friendly_general = self.friendlyGeneral
            self._networkx_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
            self._networkx_finder.intergeneral_analysis = islands.intergeneral_analysis
        if self._pymax_finder is not None:
            self._pymax_finder.perf_timer = self.perf_timer
            self._pymax_finder.log_debug = self.log_debug
            self._pymax_finder.friendly_general = self.friendlyGeneral
            self._pymax_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
            self._pymax_finder._intergeneral_analysis = islands.intergeneral_analysis
            if self._pymax_finder._nx_finder is not None:
                self._pymax_finder._nx_finder.perf_timer = self.perf_timer
                self._pymax_finder._nx_finder.log_debug = self.log_debug
                self._pymax_finder._nx_finder.friendly_general = self.friendlyGeneral
                self._pymax_finder._nx_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
                self._pymax_finder._nx_finder.intergeneral_analysis = islands.intergeneral_analysis
        if self._ortools_finder is not None:
            self._ortools_finder.perf_timer = self.perf_timer
            self._ortools_finder.log_debug = self.log_debug
            self._ortools_finder.friendly_general = self.friendlyGeneral
            self._ortools_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
            self._ortools_finder._intergeneral_analysis = islands.intergeneral_analysis
            if self._ortools_finder._nx_finder is not None:
                self._ortools_finder._nx_finder.perf_timer = self.perf_timer
                self._ortools_finder._nx_finder.log_debug = self.log_debug
                self._ortools_finder._nx_finder.friendly_general = self.friendlyGeneral
                self._ortools_finder._nx_finder.use_backpressure_from_enemy_general = self.use_backpressure_from_enemy_general
                self._ortools_finder._nx_finder.intergeneral_analysis = islands.intergeneral_analysis
        self.bonus_capture_point_matrix = bonusCapturePointMatrix
        self._island_econ_value_memo.clear()
        self._island_army_memo.clear()
        self._friendly_island_supply_army_memo.clear()
        self._friendly_tile_gather_contribution_memo.clear()
        self._friendly_island_gather_tile_contributions_memo.clear()
        self._friendly_island_low_army_tile_count_memo.clear()
        self._friendly_island_has_player_tile_memo.clear()
        self._hard_negative_tile_memo.clear()
        self.offensive_micro_sources = offensive_micro_sources
        if offensive_micro_sources:
            negativeTiles = set(negativeTiles or ()) | offensive_micro_sources
        self.negative_tiles = negativeTiles
        self.threat_blocking_tiles = threatBlockingTiles
        self.constrained_flow_paths = constrainedFlowPaths
        self.enemy_attack_path_tiles = enemyAttackPathTiles
        if army_override_matrix is not None:
            self.army_override_matrix = army_override_matrix

        # Phase 0: Build flow graph
        with self.perf_timer.begin_move_event('V2 phase0 _ensure_flow_graph_exists'):
            self._ensure_flow_graph_exists(islands, turns, negativeTiles, view_info=viewInfo)

        # Phase 1 / 1.5: Enumerate border pairs and compute stream ordering metadata
        with self.perf_timer.begin_move_event('V2 phase1 _detect_target_crossable + _enumerate_border_pairs'):
            target_crossable = self._detect_target_crossable_friendly_islands(
                islands, self.flow_graph, self.team, self.target_team
            )
            border_pairs = self._enumerate_border_pairs(
                self.flow_graph, islands, self.team, self.target_team, target_crossable
            )

        # Phase 2: Build per-border gather/capture lookup tables
        with self.perf_timer.begin_move_event('V2 phase2 _process_flow_into_flow_army_turns'):
            lookup_tables = self._process_flow_into_flow_army_turns(
                border_pairs, self.flow_graph, target_crossable, turns
            )

        # Phase 3: Enrich capture entries with minimum gather support
        with self.perf_timer.begin_move_event('V2 phase3 _postprocess_flow_stream_gather_capture_lookup_pairs'):
            self._postprocess_flow_stream_gather_capture_lookup_pairs(lookup_tables, turn_budget=turns)
        self.last_lookup_tables = lookup_tables

        # These leafMoves are frontier expansion edge candidates used as plan-construction inputs.
        # They are unrelated to the gather-tree leaf-ordering value funcs used after a gather forest is built.
        if leafMoves is not None:
            with self.perf_timer.begin_move_event('V2 phase3.5 add edge extensions'):
                additional_options = additional_options.copy()
                addlPaths = ExpandUtils.find_all_two_move_edge_cap_combinations(
                    self.map,
                    leafMoves,
                    negativeTiles,
                    searchingPlayer=self.map.player_index,
                    targetTeam=self.target_team,
                    bonusMatrix=bonusCapturePointMatrix,
                    armyOverrideMatrix=self.army_override_matrix,
                    direct_capture_turns=turns if 2 <= turns <= 4 else 0,
                )
                additional_options.extend(addlPaths)

        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
        # compute the freed-turn price once so external-option conversion and
        # the grouped knapsack share the same pricing-active decision.
        freedTurnPrice = self._get_freed_turn_price()

        # Process additional_options (intercepts, etc.) into MKCP-compatible format
        external_options: list[ExternalPlanOption] = []
        if additional_options:
            with self.perf_timer.begin_move_event('FE phase3.5 prepare external options'):
                external_options = self._convert_additional_options_to_external(
                    additional_options, turns, preserve_pricing_baselines=freedTurnPrice > 0.0)

        # Phase 4: Solve grouped knapsack for turn budget (includes external options like intercepts)
        with self.perf_timer.begin_move_event('V2 phase4 _solve_grouped_knapsack'):
            solution = self._solve_grouped_knapsack(
                lookup_tables, turns, external_options, freed_turn_price=freedTurnPrice,
                view_info=viewInfo)

        if not self.use_simple_flow_stream_maximization:
            # Phase 6: Optional local post-optimization
            with self.perf_timer.begin_move_event('V2 phase6 _post_optimize_locally'):
                solution = self._post_optimize_locally(solution, lookup_tables, turns, external_options)

        # Phase 5: Convert chosen entries into GatherCapturePlan objects
        with self.perf_timer.begin_move_event('V2 phase5 _materialize_plans'):
            plans = self._materialize_plans(solution)

        result = self.build_plan_collection_with_calculated_stats(plans, turns)
        return result

    def build_plan_collection_with_calculated_stats(self, plans: list[TilePlanInterface], turns: int) -> FlowExpansionPlanOptionCollection:
        result = FlowExpansionPlanOptionCollection()
        total_econ = 0
        total_en_caps = 0
        total_neut_caps = 0
        total_en_city_caps = 0
        total_neut_city_caps = 0
        total_gather_tiles = 0
        total_gathered = 0
        true_total_gathered = 0
        total_en_army_capped = 0
        total_turns = 0
        teams = self.map.team_ids_by_player_index
        targetTeam = self.target_team
        frTeam = self.team
        for plan in plans:
            total_turns += plan.length
            total_econ += plan.econValue
            for t in plan.tileSet:
                tTeam = teams[t.player]
                if tTeam == frTeam:
                    total_gather_tiles += 1
                    total_gathered += t.army - 1
                    true_total_gathered += t.army - 1
                else:
                    true_total_gathered -= t.army + 1
                    if tTeam == targetTeam:
                        total_en_caps += 1
                        if t.isCity:
                            total_en_city_caps += 1
                        total_en_army_capped += t.army
                    elif tTeam == -1:
                        total_neut_caps += 1
                        if t.isCity:
                            total_neut_city_caps += 1

        if self.log_debug:
            friendly_players = self._get_players_for_team(self.team)
            target_players = self._get_players_for_team(self.target_team)
            for idx, plan in enumerate(plans):
                logbook.warning(
                    f"FE_RETURN_OPTION idx={idx} type={type(plan).__name__} "
                    f"first={self._format_plan_first_move_for_log(plan)} "
                    f"len={plan.length} delay={plan.requiredDelay} econ={plan.econValue:.2f} "
                    f"\r\n pathTiles={self._format_plan_tile_sequence_for_log(plan.tileList, friendly_players, target_players)} "
                    f"\r\n tileSet={self._format_plan_tile_sequence_for_log(sorted(plan.tileSet, key=lambda t: (t.y, t.x)), friendly_players, target_players)} "
                    f"\r\n plan={plan}"
                )
        result.total_turns = total_turns
        result.total_econ = total_econ
        result.total_en_caps = total_en_caps
        result.total_neut_caps = total_neut_caps
        result.total_en_city_caps = total_en_city_caps
        result.total_neut_city_caps = total_neut_city_caps
        result.total_gather_tiles = total_gather_tiles
        result.total_gathered = total_gathered
        result.true_total_gathered = true_total_gathered
        result.total_en_army_capped = total_en_army_capped
        result.expansion_options = plans

        if total_turns > turns or self.log_debug:
            plan_details = f'{result}\r\n    ' + '\r\n    '.join(
                f"{opt}: {'|'.join(f'{t.x},{t.y}' for t in sorted(opt.tiles, key=lambda t2: self.island_builder.intergeneral_analysis.aMap.raw[t2.tile_index]))}"
                for opt in plans
            )
            if total_turns > turns:
                raise AssertionError(f'Requested {turns} but received {total_turns} turns worth of plans.\r\n  {plan_details}')
        return result

    def _get_players_for_team(self, team: int) -> list[int]:
        return [
            player_index
            for player_index, player_team in enumerate(self.map.team_ids_by_player_index)
            if player_team == team
        ]

    def _format_plan_first_move_for_log(self, plan: TilePlanInterface | None) -> str:
        if plan is None:
            return 'None'
        move = plan.get_first_move()
        if move is None:
            return 'None'
        return f'{move.source}->{move.dest} srcArmy={move.source.army} destPlayer={move.dest.player} destArmy={move.dest.army}'

    def _format_plan_tile_sequence_for_log(
            self,
            tiles: typing.Iterable[Tile],
            friendly_players: list[int],
            target_players: list[int]
    ) -> str:
        return '[' + ', '.join(
            self._format_plan_tile_for_log(tile, friendly_players, target_players)
            for tile in tiles
        ) + ']'

    def _format_plan_tile_for_log(
            self,
            tile: Tile,
            friendly_players: list[int],
            target_players: list[int]
    ) -> str:
        if tile.player in friendly_players:
            kind = 'friendly'
        elif tile.player in target_players:
            kind = 'enemy'
        elif tile.player < 0:
            kind = 'neutral'
        else:
            kind = 'other'
        return (
            f'({tile.x},{tile.y})'
            f':{kind}:p{tile.player}:team{self._diag_tile_team(tile)}'
            f':army{tile.army}:vis{tile.visible}:disc{tile.discovered}'
        )

    def _get_tile_army(self, tile: Tile) -> int:
        """Returns the army amount for a tile, using army_override_matrix if set."""
        if self.army_override_matrix is not None:
            return self.army_override_matrix.raw[tile.tile_index]
        return tile.army

    def _get_island_army(self, island: TileIsland) -> int:
        """Returns the army amount for an island, using army_override_matrix if set."""
        if self.army_override_matrix is not None:
            island_id = island.unique_id
            memoized = self._island_army_memo.get(island_id)
            if memoized is not None:
                return memoized
            army = sum(self.army_override_matrix.raw[tile.tile_index] for tile in island.tile_set)
            self._island_army_memo[island_id] = army
            return army
        return island.sum_army

    def _get_networkx_finder(self) -> NetworkXFlowDirectionFinder:
        """Lazily construct the NetworkX-backed flow direction finder."""
        if self._networkx_finder is None:
            assert self.island_builder is not None, '_get_networkx_finder requires island_builder to be set'
            self._networkx_finder = NetworkXFlowDirectionFinder(
                self.map,
                self.island_builder.intergeneral_analysis,
                friendly_general=self.friendlyGeneral,
                use_backpressure_from_enemy_general=self.use_backpressure_from_enemy_general,
                perf_timer=self.perf_timer,
                log_debug=self.log_debug,  # enable debug logging for comparison
                invalid_flow_renderer=None,  # TODO: Add renderer if needed
            )
        self._networkx_finder.configure(self.team, self.target_team, self.enemyGeneral)
        return self._networkx_finder

    def _get_pymax_finder(self) -> PyMaxFlowDirectionFinder:
        """Lazily construct the PyMaxflow-backed flow direction finder. Mirrors the
        construction pattern in ArmyFlowExpander._get_pymax_flow_direction_finder."""
        if self._pymax_finder is None:
            self._pymax_finder = PyMaxFlowDirectionFinder(
                self.map,
                self.island_builder.intergeneral_analysis,
                self.perf_timer,
                self.log_debug,
                self.use_backpressure_from_enemy_general,
                self.friendlyGeneral,
                self.live_render_invalid_flow_config,
            )
        self._pymax_finder.configure(self.team, self.target_team, self.enemyGeneral)
        return self._pymax_finder

    def _get_ortools_finder(self) -> OrToolsFlowDirectionFinder:
        """Lazily construct the OR-Tools-backed flow direction finder."""
        if self._ortools_finder is None:
            self._ortools_finder = OrToolsFlowDirectionFinder(
                self.map,
                self.island_builder.intergeneral_analysis,
                self.perf_timer,
                self.log_debug,
                self.use_backpressure_from_enemy_general,
                self.friendlyGeneral,
                self.live_render_invalid_flow_config,
            )
        self._ortools_finder.army_override_matrix = self.army_override_matrix
        if self._ortools_finder.threat_blocking_tiles is not self.threat_blocking_tiles:
            self._ortools_finder.threat_blocking_tiles = self.threat_blocking_tiles
            self._ortools_finder.invalidate_cache()
        if self._ortools_finder.constrained_flow_paths is not self.constrained_flow_paths:
            self._ortools_finder.constrained_flow_paths = self.constrained_flow_paths
            self._ortools_finder.invalidate_cache()
        self._ortools_finder.configure(self.team, self.target_team, self.enemyGeneral)
        return self._ortools_finder

    def _get_flow_direction_finder(self, method: FlowGraphMethod | None = None) -> FlowDirectionFinderABC:
        """Dispatch to the correct concrete finder for the requested flow method.
        Mirrors ArmyFlowExpander._get_flow_direction_finder so V2 supports the same
        FlowGraphMethod values as the legacy expander."""
        if method is None:
            method = self.method
        if method in (FlowGraphMethod.PyMaxflowBoykovKolmogorov, FlowGraphMethod.PyMaxflowWithNodeSplitting):
            return self._get_pymax_finder()
        if method == FlowGraphMethod.OrToolsSimpleMinCost:
            return self._get_ortools_finder()
        return self._get_networkx_finder()

    def _ensure_flow_graph_exists(self, islands: TileIslandBuilder, turns: int, negativeTiles: TileSet | None = None, view_info: ViewInfo | None = None) -> None:
        """Build or reuse the flow graph using whichever finder backs self.method.

        This used to be hardcoded to NetworkXFlowDirectionFinder; it now mirrors
        ArmyFlowExpander's dispatcher so PyMaxflow-based methods (BoykovKolmogorov /
        WithNodeSplitting) actually run their concrete finder instead of silently
        falling back to NetworkX.
        """
        self.island_builder = islands
        finder = self._get_flow_direction_finder(self.method)

        our_islands = islands.tile_islands_by_player[self.map.player_index]
        target_islands = islands.tile_islands_by_team_id[self.target_team]

        # INVARIANT: Every flow expansion attempt is ALWAYS feasible by construction.
        # The min-cost-flow graph is built with a fake balancing node that absorbs any
        # excess supply/demand, so there is NO legitimate scenario where the solver should
        # return INFEASIBLE. If build_flow_graph raises OrToolsSolveError (INFEASIBLE), that
        # is ALWAYS a BUG in the expander's graph setup (e.g. wrong target-general team
        # attribution, unbalanced supply/demand, or an unreachable demand island) and MUST
        # be fixed at the root cause in the graph builder. Do NOT wrap this in a try/except
        # fallback - swallowing the error just hides the underlying graph-construction bug.
        self.flow_graph = finder.build_flow_graph(
            islands,
            our_islands,
            target_islands,
            self.map.player_index,
            turns=turns,
            blockGatherFromEnemyBorders=True,
            negativeTiles=negativeTiles,
            includeNeutralDemand=self._allow_neut_only_flow,
            method=self.method,
        )
        self.debug_fake_escape_usage_by_island = dict(self.flow_graph.debug_fake_escape_usage_by_island)
        self.enemyGeneral = finder.enemy_general
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_not_throw_ortools_infeasible_on_flow_expansion:
        # fundamental decision logging: an INFEASIBLE first min-cost-flow solve forced the
        # lazy directed repair to bridge trapped islands to the fake node, which changes
        # which tiles the flow expansion can route army through - surface that in viewInfo.
        if view_info is not None and self.flow_graph.infeasible_repair_triggered:
            view_info.add_info_line(
                f'FE flow repair: {len(self.flow_graph.infeasible_repair_source_islands)} src, '
                f'{len(self.flow_graph.infeasible_repair_sink_islands)} snk'
            )

    def _enumerate_border_pairs(
        self,
        flow_graph: IslandMaxFlowGraph,
        islands: TileIslandBuilder,
        my_team: int,
        target_team: int,
        target_crossable_islands: set[int]
    ) -> list[FlowBorderPairKey]:
        """Phase 1: Enumerate valid friendly-target border pairs"""
        border_pairs = []

        flowLookups = [
            flow_graph.flow_node_lookup_by_island_no_neut,
        ]
        if self._allow_neut_only_flow:
            flowLookups.append(flow_graph.flow_node_lookup_by_island_inc_neut)

        for friendly_island in islands.tile_islands_by_team_id[my_team]:
            if friendly_island.unique_id in target_crossable_islands:
                if self.log_debug:
                    logbook.info(f"  Skipping border pair source target-crossable friendly island {self._diag_island_summary(friendly_island)}")
                continue

            to = {}
            for flow_lookup in flowLookups:
                if friendly_island.unique_id not in flow_lookup:
                    if self.log_debug:
                        logbook.info(f"  Flow lookup missing friendly: friendly {friendly_island.unique_id} {friendly_island.tiles_by_army[0]}")
                    continue

                friendly_node = flow_lookup[friendly_island.unique_id]
                for edge in friendly_node.flow_to:
                    target_island = edge.target_flow_node.island
                    if target_island.team == my_team:
                        if target_island.unique_id not in target_crossable_islands:
                            continue
                    elif target_island.team != target_team and target_island.team != -1:
                        if self.log_debug:
                            logbook.info(
                                f"  Flow lookup target: friendly {friendly_island.unique_id} {friendly_island.tiles_by_army[0]}, target {target_island.unique_id} {target_island.tiles_by_army[0]} team {target_island.team} was not target team and not target crossable, skipping as border pair (can still be traversed by other gathers, though)")
                        continue

                    # TODO THIS SHOULD HAVE BEEN BLOCKED AT THE .solve() FLOW LEVEL, WE SHOULD NEVER EVER HAVE FLOW THAT IS BLOCKED EVEN ROUTED.
                    if self._is_blocked_by_threat_blocking_tiles(friendly_island, target_island):
                        raise Exception(f"  SHOULD NOT BE REACHABLE IF .solve() DONE RIGHT. WOULD BE Skipping border pair {self._diag_island_anchor(friendly_island)}->{self._diag_island_anchor(target_island)}: threat blocking tile constraint")
                        if self.log_debug:
                            logbook.info(f"  Skipping border pair {self._diag_island_anchor(friendly_island)}->{self._diag_island_anchor(target_island)}: threat blocking tile constraint")
                        continue

                    if edge.edge_army > 0:
                        flow = to.get(edge.target_flow_node.island.unique_id, 0)
                        to[edge.target_flow_node.island.unique_id] = flow + edge.edge_army
                    elif self.log_debug:
                        logbook.info(f"  Flow lookup {edge.edge_army} flow to target: friendly {friendly_island.unique_id} {friendly_island.tiles_by_army[0]}, target {target_island.unique_id} {target_island.tiles_by_army[0]} skipped due to low edge army.")

            tile_islands_by_unique_id = self.island_builder.tile_islands_by_unique_id
            for (target_island_id, edgeArmySum) in sorted(to.items(), key=lambda b: (b[1], tile_islands_by_unique_id[b[0]].tile_count_all_adjacent_friendly), reverse=True):
                target_island = tile_islands_by_unique_id[target_island_id]
                border_pair = FlowBorderPairKey(
                    friendly_island_id=friendly_island.unique_id,
                    target_island_id=target_island.unique_id,
                    # flow=edgeArmySum
                )
                border_pairs.append(border_pair)
                if self.log_debug:
                    logbook.info(f"Added border pair: friendly {self._diag_island_summary(friendly_island)} -> target {self._diag_island_summary(target_island)} (flow {edgeArmySum})")

        return border_pairs

    def _is_blocked_by_threat_blocking_tiles(
        self,
        friendly_island: 'TileIsland',
        target_island: 'TileIsland',
    ) -> bool:
        if not self.threat_blocking_tiles:
            return False

        for source_tile in friendly_island.tile_set:
            block_info = self.threat_blocking_tiles.get(source_tile, None)
            if block_info is None:
                continue
            for blocked_destination in block_info.blocked_destinations:
                if blocked_destination in target_island.tile_set:
                    return True

        return False

    def _detect_target_crossable_friendly_islands(
        self,
        islands: TileIslandBuilder,
        flow_graph: IslandMaxFlowGraph,
        my_team: int,
        target_team: int
    ) -> set[int]:
        """
        Detect friendly islands that should be treated as target-side crossing nodes.

        A friendly island is target crossable when:
        - it is a friendly island
        - the max-flow graph shows more non-friendly flow sources than friendly flow sources
        - its parent island contains no more than 1/3 of the friendly team's total tile count,
          UNLESS it is a genuine through-node (exclusively non-friendly inflow plus positive
          outflow), which bypasses the parent-size heuristic as a crossing waypoint
        - it does not contain more army than its neighboring enemy islands combined, unless it
          is sparse enough (avg <= 3 army/tile) to be cheaply crossable
        - the max-flow graph shows pathing into the friendly island from non-friendly sources
        """
        target_crossable = set()

        # Calculate total friendly tile count for the 1/3 threshold
        total_friendly_tiles = sum(
            island.tile_count
            for island in islands.tile_islands_by_team_id[my_team]
        )
        max_crossable_parent_tiles = total_friendly_tiles / 3

        def _is_small_enough_to_cross(island) -> bool:
            parent_tile_count = island.full_island.tile_count if island.full_island is not None else island.tile_count
            return parent_tile_count <= max_crossable_parent_tiles

        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_flow_across_neutrals_where_possible:
        # sparse islands (avg <=3 army/tile) are cheap enough to cross regardless of neighboring
        # enemy strength; only dense stacks must still prove they do not outweigh adjacent enemies.
        def _has_crossable_army(island) -> bool:
            if island.sum_army <= 3 * island.tile_count:
                return True
            neighboring_enemy_army = sum(border_island.sum_army for border_island in island.border_islands if border_island.team == target_team)
            return island.sum_army <= neighboring_enemy_army

        for island in islands.all_tile_islands:
            if island.team != my_team:
                continue

            # Check if flow graph shows direct non-friendly flow into this island.
            # An island is crossable if flow comes from non-friendly sources (enemy or neutral).
            non_friendly_flow_in_count = 0
            friendly_flow_in_count = 0
            has_non_friendly_flow_in = False
            has_outgoing_flow = False

            # Check both neutral-inclusive and enemy-only flow graphs
            for flow_lookup in [
                flow_graph.flow_node_lookup_by_island_no_neut,
                flow_graph.flow_node_lookup_by_island_inc_neut if self._allow_neut_only_flow else None,
            ]:
                if flow_lookup is None:
                    continue
                flow_node = flow_lookup.get(island.unique_id, None)
                if flow_node is None:
                    continue
                for edge in flow_node.flow_from:
                    if edge.edge_army <= 0:
                        continue
                    source_team = edge.source_flow_node.island.team
                    if source_team != my_team:
                        non_friendly_flow_in_count += 1
                        has_non_friendly_flow_in = True
                    else:
                        friendly_flow_in_count += 1
                has_outgoing_flow = has_outgoing_flow or any(edge.edge_army > 0 for edge in flow_node.flow_to)

            # Must have more non-friendly flow sources than friendly flow sources
            if non_friendly_flow_in_count <= friendly_flow_in_count:
                continue

            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_flow_across_neutrals_where_possible:
            # a genuine through-node (exclusively non-friendly inflow plus positive outflow) is a
            # crossing waypoint rather than a parent-size-gated outpost, so it bypasses the 1/3
            # parent heuristic that would otherwise reject large-parent islands like (5,8).
            only_non_friendly_through_flow = friendly_flow_in_count == 0 and has_outgoing_flow

            if not only_non_friendly_through_flow and not _is_small_enough_to_cross(island):
                continue

            if not _has_crossable_army(island):
                continue

            if has_non_friendly_flow_in:
                target_crossable.add(island.unique_id)
                if self.log_debug:
                    logbook.info(f"Marked island {self._diag_island_summary(island)} as target-crossable: "
                             f"non_friendly_flow_in={non_friendly_flow_in_count}, friendly_flow_in={friendly_flow_in_count}, "
                             f"size={island.tile_count}, max_crossable_parent_tiles={max_crossable_parent_tiles:.2f}")

        # Propagate crossability via island border adjacency: any friendly island that borders
        # an already-crossable island and passes conditions 1-3 is also crossable.
        # Uses border_islands (not flow edges) so tiles not in the flow graph are handled too.
        # Repeat until stable to cover chains of arbitrary length.
        changed = True
        while changed:
            changed = False
            # TODO just iterate target_crossable.border_islands, the fuck? Don't iterate all islands in a fucking loop
            for island in islands.all_tile_islands:
                if island.unique_id in target_crossable:
                    continue
                if island.team != my_team:
                    continue
                if not _is_small_enough_to_cross(island):
                    continue
                if not _has_crossable_army(island):
                    continue
                # Must touch at least one enemy island (condition 2 relaxed: eb >= 1 sufficient
                # during propagation, since the chain anchor already established enemy contact)
                touches_enemy = any(b.team == target_team for b in island.border_islands)
                if not touches_enemy:
                    continue
                # Propagate if any bordering friendly island is already crossable
                for border_island in island.border_islands:
                    if border_island.unique_id in target_crossable:
                        target_crossable.add(island.unique_id)
                        changed = True
                        if self.log_debug:
                            logbook.info(f"Propagated island {self._diag_island_summary(island)} as target-crossable via border adjacency: "
                                     f"via={self._diag_island_summary(border_island)}, size={island.tile_count}, max_crossable_parent_tiles={max_crossable_parent_tiles:.2f}")
                        break

        # Update cache
        self._target_crossable_cache = target_crossable

        if self.log_debug:
            logbook.info(
                f"[TARGET_CROSSABLE] EXIT: found {len(target_crossable)} target-crossable islands: "
                f"{[self._diag_island_summary(island) for island in islands.all_tile_islands if island.unique_id in target_crossable]}"
            )

        return target_crossable

    class BorderPairStreamPotential(object):
        def __init__(
            self,
            border_pair: FlowBorderPairKey,
            econ_value_potential: float,
            cap_army_potential: int,
            gather_turns_potential: int,
            gather_army_potential: int,
            friendly_stream: list[IslandFlowNode],
            target_stream: list[IslandFlowNode],
            friendly_node: IslandFlowNode,
            target_node: IslandFlowNode,
            target_node_potentials: dict[int, TargetStreamNodePotential],
        ):
            self.border_pair = border_pair
            self.econ_value_potential = econ_value_potential
            self.cap_army_potential = cap_army_potential
            self.gather_turns_potential = gather_turns_potential
            self.gather_army_potential = gather_army_potential
            self.friendly_stream = friendly_stream
            self.target_stream = target_stream
            self.friendly_node = friendly_node
            self.target_node = target_node
            self.target_node_potentials = target_node_potentials

    def _build_border_pair_stream_data(
        self,
        border_pair: FlowBorderPairKey,
        flow_graph: IslandMaxFlowGraph,
        target_crossable_islands: set[int],
        turn_budget: int,
        node_potentials: dict[int, TargetStreamNodePotential] | None = None,
    ) -> BorderPairStreamPotential:
        """Phase 1: Build directional stream traversals for a border pair"""

        # Get the flow nodes for the border pair
        friendly_node = None
        target_node = None

        # Check both flow graph variants
        lookup = None
        for flow_lookup in [
            flow_graph.flow_node_lookup_by_island_no_neut,
            flow_graph.flow_node_lookup_by_island_inc_neut if self._allow_neut_only_flow else None,
        ]:
            if flow_lookup is None:
                continue
            friendly_node = flow_lookup.get(border_pair.friendly_island_id, None)
            target_node = flow_lookup.get(border_pair.target_island_id, None)
            if (friendly_node is not None and target_node is not None):
                lookup = flow_lookup
                break

        if friendly_node is None or target_node is None:
            return None

        flow_lookup = lookup
        if self.log_debug:
            logbook.info(
                f'STREAM_DATA bp={self._diag_border_pair_anchor(border_pair)}: '
                f'target_crossable_islands={target_crossable_islands} '
                f'flow_lookup_size={len(flow_lookup) if flow_lookup else 0}'
            )
        # Build downstream target stream traversal — walk starting AT the target
        # border node. Starting from the friendly source would fork into sibling
        # border pairs that share the same friendly node (friendly.flow_to often
        # contains multiple target neighbours, each of which is its own border pair).
        # Built before the upstream stream so the gather traversal can pull in friendly
        # islands physically adjacent to the neutral nodes captured along this target stream.
        target_stream, target_node_potentials = self._build_downstream_stream(
            target_node, target_crossable_islands, flow_graph, turn_budget, border_pair, node_potentials
        )

        friendly_stream = self._build_upstream_stream(
            friendly_node, target_crossable_islands, flow_lookup, target_stream
        )

        # Calculate potential values from streams
        # Econ value potential: total economic value from target stream
        econ_value_potential = sum(
            self._calculate_island_econ_value(node.island, target_crossable_islands)
            for node in target_stream
        )

        # Cap army potential: total army required to capture all targets
        # = sum of defender armies + tiles traversed (one per tile) + 1 for final capture
        cap_army_potential = sum(
            node.island.sum_army + node.island.tile_count
            for node in target_stream
        )

        # Gather turns potential: total tiles in friendly stream (turns to gather)
        gather_tile_count = sum(node.island.tile_count for node in friendly_stream)
        gather_turns_potential = gather_tile_count - 1

        # Gather army potential: total army available from friendly stream
        gather_army_potential = sum(node.island.sum_army for node in friendly_stream) - gather_tile_count

        if self.log_debug and SHOULD_LOG_BORDER_PAIR_STREAM_DATA_VERBOSE:
            logbook.info(
                f'STREAM_DATA bp={self._diag_border_pair_anchor(border_pair)}: '
                f'econ_potential={econ_value_potential:.1f} cap_army={cap_army_potential} '
                f'gather_turns={gather_turns_potential} gather_army={gather_army_potential} '
                f'friendly_stream=['
                + ', '.join(f'{self._diag_island_anchor(n.island)}({n.island.tile_count}t {n.island.sum_army}a flow_from={[self._diag_island_anchor(e.source_flow_node.island) for e in n.flow_from]})' for n in friendly_stream)
                + f'] target_stream=['
                + ', '.join(f'{self._diag_island_anchor(n.island)}({n.island.tile_count}t)' for n in target_stream)
                + f']'
            )

        return self.BorderPairStreamPotential(
            border_pair=border_pair,
            econ_value_potential=econ_value_potential,
            cap_army_potential=cap_army_potential,
            gather_turns_potential=gather_turns_potential,
            gather_army_potential=gather_army_potential,
            friendly_stream=friendly_stream,
            target_stream=target_stream,
            friendly_node=friendly_node,
            target_node=target_node,
            target_node_potentials=target_node_potentials,
        )

    def _build_upstream_stream(
        self,
        start_node: IslandFlowNode,
        target_crossable_islands: set[int],
        flow_lookup: dict[int, IslandFlowNode] | None = None,
        target_stream: list[IslandFlowNode] | None = None,
    ) -> list[IslandFlowNode]:
        """Build upstream traversal from friendly border node using priority queue.

        Uses a priority queue with heuristic = sum_army / tile_count, preferring
        islands with higher army density.

        Flow edges (flow_from) are created only between islands that are in each
        other's border_islands (see NetworkXFlowDirectionFinder.build_network_graph),
        and border_islands is strictly asserted as tile-adjacent in
        TileIslandBuilder.debug_verify_all_islands. Therefore every edge we walk
        here is guaranteed to connect two spatially adjacent islands — no
        per-tile adjacency check is needed.

        Also includes friendly islands that flow into target_crossable_islands
        (neutral crossing nodes), to capture side-feeding gather support.
        """

        visited = set()
        stream = []

        # Priority queue: (-heuristic, island_id, node, upstream_army_sum)
        # Negative heuristic for max-heap behavior (higher = better)
        frontier = []

        # Calculate initial heuristic for start node
        start_island = start_node.island
        if start_island.team == self.team:
            start_heuristic = start_island.sum_army / max(start_island.tile_count, 1)
            heapq.heappush(frontier, (-start_heuristic, start_island.unique_id, start_node, start_island.sum_army))
            visited.add(start_island.unique_id)

        # Also add friendly islands that flow into target_crossable_islands
        # This captures side-feeding islands that don't flow directly to the friendly border node
        if flow_lookup is not None:
            for target_island_id in target_crossable_islands:
                target_node = flow_lookup.get(target_island_id)
                if target_node is None:
                    continue
                for edge in target_node.flow_from:
                    src = edge.source_flow_node
                    src_island = src.island
                    if src_island.unique_id in visited:
                        continue
                    if src_island.team != self.team:
                        continue
                    heuristic = src_island.sum_army / max(src_island.tile_count, 1)
                    heapq.heappush(frontier, (-heuristic, src_island.unique_id, src, src_island.sum_army))
                    visited.add(src_island.unique_id)

        # Pull in friendly islands physically adjacent to the neutral nodes in the capture
        # (target/downstream) stream. When a plan captures a neutral crossing corridor, friendly
        # army sitting alongside that corridor can be gathered sideways into it to fund the deeper
        # captures, even though MinCostFlow did not route flow through those friendlies. This mirrors
        # the physical-adjacency ('border_adj') fallback that _build_downstream_stream already uses to
        # extend the capture path past un-routed neutrals. border_islands is strictly tile-adjacent
        # (TileIslandBuilder.debug_verify_all_islands), so the gather stream stays spatially connected.
        # UnitTests/test_FlowExpansion_*.py::test_builds_flow_plan_gathering_through_neutral_border_crossings
        if target_stream is not None and flow_lookup is not None:
            target_stream_island_ids = {node.island.unique_id for node in target_stream}
            for target_stream_node in target_stream:
                if target_stream_node.island.team != -1:
                    continue
                for neighbor_island in target_stream_node.island.border_islands:
                    if neighbor_island.unique_id in visited:
                        continue
                    if neighbor_island.team != self.team:
                        continue
                    neighbor_node = flow_lookup.get(neighbor_island.unique_id)
                    if neighbor_node is None:
                        continue
                    # Only pull in genuine side-feeders of THIS capture path. A neighbouring friendly
                    # qualifies when nothing is routed into it (empty flow_from) AND its own routed
                    # output (flow_to), if any, feeds only islands that this border pair is already
                    # capturing (they are in target_stream). That identifies army sitting alongside the
                    # neutral corridor with nowhere else to go. Friendlies routed elsewhere (e.g. toward
                    # the general or a different target) are gathered by the pair they belong to; adding
                    # them here would pollute unrelated pairs' gather streams and change their plans.
                    if neighbor_node.flow_from:
                        continue
                    if any(edge.target_flow_node.island.unique_id not in target_stream_island_ids for edge in neighbor_node.flow_to):
                        continue
                    heuristic = neighbor_island.sum_army / max(neighbor_island.tile_count, 1)
                    heapq.heappush(frontier, (-heuristic, neighbor_island.unique_id, neighbor_node, neighbor_island.sum_army))
                    visited.add(neighbor_island.unique_id)

        while frontier:
            _, _, current_node, upstream_army = heapq.heappop(frontier)

            # Add to stream
            stream.append(current_node)

            if self.log_debug and SHOULD_LOG_UPSTREAM_PRIORITY_QUEUE_INTERNALS:
                logbook.info(
                    f'UPSTREAM_PQ node={current_node.island.unique_id}({current_node.island!r}) '
                    f'heuristic={upstream_army / max(current_node.island.tile_count, 1):.2f} '
                    f'upstream_army={upstream_army}'
                )

            # Explore upstream neighbors
            routed_friendly = False
            for edge in current_node.flow_from:
                src = edge.source_flow_node
                src_island = src.island

                if src_island.team == self.team:
                    routed_friendly = True

                if src_island.unique_id in visited:
                    continue
                if src_island.team != self.team:
                    if self.log_debug and SHOULD_LOG_UPSTREAM_PRIORITY_QUEUE_INTERNALS:
                        logbook.info(
                            f'UPSTREAM_PQ  SKIP non-friendly: {src_island.unique_id}(team={src_island.team})'
                        )
                    continue

                # Calculate heuristic: sum_army / tile_count
                # Higher army density = higher priority for gathering
                heuristic = src_island.sum_army / max(src_island.tile_count, 1)

                # Track total upstream army (current upstream + this island's army)
                # This is used for gather calculations, not for priority
                total_upstream_army = upstream_army + src_island.sum_army

                visited.add(src_island.unique_id)
                heapq.heappush(frontier, (-heuristic, src_island.unique_id, src, total_upstream_army))

            # Tests/test_Expansion.py::test_should_expand_into_enemy_land_down_attack_line_not_east_neutrals
            # Routed provenance (flow_from) is not guaranteed to reach a gatherable
            # friendly island: the solver can forward demand-saturation flow through a
            # NEUTRAL transit island back into friendly land (live u3LANpceP t73 routed
            # 366@(9,6) -> 604@(8,6) -> 592@(7,6)), so the border's upstream chain
            # dead-ends on a non-friendly node while the real army (e.g. the general)
            # sits one corridor over and is physically gatherable. When no routed
            # friendly inflow exists, the stream also walks border_islands — mirroring
            # the physical-adjacency fallback that _build_downstream_stream already
            # applies on the capture side. Nodes that do have routed friendly inflow
            # keep their solver-provenance stream unchanged.
            # border_islands is strictly tile-adjacent (TileIslandBuilder.debug_verify_all_islands).
            if flow_lookup is not None and not routed_friendly:
                for neighbor_island in current_node.island.border_islands:
                    if neighbor_island.unique_id in visited:
                        continue
                    if neighbor_island.team != self.team:
                        continue
                    # Gather moves flow from the neighbour INTO the current island; if
                    # that direction is threat-blocked it is not a usable source.
                    if self._is_blocked_by_threat_blocking_tiles(neighbor_island, current_node.island):
                        continue
                    neighbor_node = flow_lookup.get(neighbor_island.unique_id)
                    if neighbor_node is None:
                        continue
                    heuristic = neighbor_island.sum_army / max(neighbor_island.tile_count, 1)
                    visited.add(neighbor_island.unique_id)
                    heapq.heappush(
                        frontier,
                        (-heuristic, neighbor_island.unique_id, neighbor_node, upstream_army + neighbor_island.sum_army),
                    )

        return stream

    def _get_or_compute_flow_stream_node_potentials(
        self,
        flow_graph: IslandMaxFlowGraph,
        target_crossable_islands: set[int],
    ) -> dict[int, TargetStreamNodePotential]:
        """Return the per-island trunk potentials for this flow graph, computing them once and caching.

        The potentials only depend on the flow graph and target_crossable_islands, so they are
        computed a single time per flow graph (two O(V+E) passes) and reused across every border pair.
        """
        if (
            self._flow_stream_node_potentials is not None
            and self._flow_stream_node_potentials_graph is flow_graph
        ):
            return self._flow_stream_node_potentials

        potentials = self._precompute_flow_stream_node_potentials(flow_graph, target_crossable_islands)
        self._flow_stream_node_potentials = potentials
        self._flow_stream_node_potentials_graph = flow_graph
        return potentials

    def _precompute_flow_stream_node_potentials(
        self,
        flow_graph: IslandMaxFlowGraph,
        target_crossable_islands: set[int],
    ) -> dict[int, TargetStreamNodePotential]:
        """Run the two single-pass trunk-value accumulations over the whole flow graph.

        Replaces the old per-border-pair BFS/DFS reachability computation
        (FE_PHASE2_COMPUTE_DOWNSTREAM_POTENTIALS) with two O(V+E) topological sweeps.
        """
        flow_lookup = flow_graph.flow_node_lookup_by_island_no_neut
        potentials: dict[int, TargetStreamNodePotential] = {}
        with self.perf_timer.begin_move_event("FE_PHASE2_PREPROCESS_UPSTREAM_POTENTIALS"):
            self.pre_process_flow_stream_upstream_potentials(flow_lookup, target_crossable_islands, potentials)
        with self.perf_timer.begin_move_event("FE_PHASE2_PREPROCESS_DOWNSTREAM_POTENTIALS"):
            self.pre_process_flow_stream_downstream_potentials(flow_lookup, target_crossable_islands, potentials)
        return potentials

    def _get_or_create_node_potential(
        self,
        potentials: dict[int, TargetStreamNodePotential],
        island_id: int,
    ) -> TargetStreamNodePotential:
        potential = potentials.get(island_id)
        if potential is None:
            potential = TargetStreamNodePotential()
            potentials[island_id] = potential
        return potential

    def _accumulate_island_upstream(
        self,
        potential: TargetStreamNodePotential,
        island: TileIsland,
        target_crossable_islands: set[int],
    ) -> None:
        """Add a single island's own stats into its upstream accumulator.

        Cities and generals are always single-tile islands so the highest-army tile is representative."""
        representative_tile = island.tiles_by_army[0]
        if island.team == self.team:
            potential.gathered_upstream_army += island.sum_army
            potential.gathered_upstream_tile_count += island.tile_count
            if representative_tile.isCity or representative_tile.isGeneral:
                potential.gathered_upstream_city_count += 1
        elif island.team == self.target_team:
            potential.captured_upstream_target_army += island.sum_army
            potential.captured_upstream_target_tile_count += island.tile_count
            if representative_tile.isCity or representative_tile.isGeneral:
                potential.captured_upstream_target_city_count += 1
        elif island.team == -1:
            potential.captured_upstream_neut_army += island.sum_army
            potential.captured_upstream_neut_tile_count += island.tile_count
            if representative_tile.isCity:
                potential.captured_upstream_neut_city_count += 1
        # econ value already returns 0 for friendly/crossing and the proper capture value for neutral/target tiles
        potential.captured_upstream_econ_value += self._calculate_island_econ_value(island, target_crossable_islands)

    def _accumulate_island_downstream(
        self,
        potential: TargetStreamNodePotential,
        island: TileIsland,
        target_crossable_islands: set[int],
    ) -> None:
        """Add a single island's own stats into its downstream accumulator (mirror of _accumulate_island_upstream)."""
        representative_tile = island.tiles_by_army[0]
        if island.team == self.team:
            potential.gathered_downstream_army += island.sum_army
            potential.gathered_downstream_tile_count += island.tile_count
            if representative_tile.isCity or representative_tile.isGeneral:
                potential.gathered_downstream_city_count += 1
        elif island.team == self.target_team:
            potential.captured_downstream_target_army += island.sum_army
            potential.captured_downstream_target_tile_count += island.tile_count
            if representative_tile.isCity or representative_tile.isGeneral:
                potential.captured_downstream_target_city_count += 1
        elif island.team == -1:
            potential.captured_downstream_neut_army += island.sum_army
            potential.captured_downstream_neut_tile_count += island.tile_count
            if representative_tile.isCity:
                potential.captured_downstream_neut_city_count += 1
        potential.captured_downstream_econ_value += self._calculate_island_econ_value(island, target_crossable_islands)

    def pre_process_flow_stream_upstream_potentials(
        self,
        flow_lookup: dict[int, IslandFlowNode],
        target_crossable_islands: set[int],
        potentials: dict[int, TargetStreamNodePotential],
    ) -> None:
        """Single O(V+E) downward pass bubbling gather/capture trunk values from gather sources.

        Begins at every node with no inbound (flow_from) edges from real nodes. When a node is
        dequeued all of its inbound edges have already been processed, so its upstream accumulator
        already holds the sum of every strictly-upstream node; we then fold in the node's own stats
        and propagate that accumulator to each downstream (flow_to) neighbour. A node becomes ready
        once all of its inbound edges have been recorded in visited_edges (Kahn topological order).
        """
        visited_edges: set[tuple[int, int]] = set()
        queue: deque[IslandFlowNode] = deque()
        for node in flow_lookup.values():
            if len(node.flow_from) == 0:
                queue.append(node)

        processed_count = 0
        while queue:
            current_node = queue.popleft()
            processed_count += 1
            current_id = current_node.island.unique_id
            current_potential = self._get_or_create_node_potential(potentials, current_id)
            self._accumulate_island_upstream(current_potential, current_node.island, target_crossable_islands)
            for edge in current_node.flow_to:
                to_node = edge.target_flow_node
                to_id = to_node.island.unique_id
                to_potential = self._get_or_create_node_potential(potentials, to_id)
                to_potential.gathered_upstream_army += current_potential.gathered_upstream_army
                to_potential.gathered_upstream_tile_count += current_potential.gathered_upstream_tile_count
                to_potential.gathered_upstream_city_count += current_potential.gathered_upstream_city_count
                to_potential.captured_upstream_target_army += current_potential.captured_upstream_target_army
                to_potential.captured_upstream_target_tile_count += current_potential.captured_upstream_target_tile_count
                to_potential.captured_upstream_target_city_count += current_potential.captured_upstream_target_city_count
                to_potential.captured_upstream_neut_army += current_potential.captured_upstream_neut_army
                to_potential.captured_upstream_neut_tile_count += current_potential.captured_upstream_neut_tile_count
                to_potential.captured_upstream_neut_city_count += current_potential.captured_upstream_neut_city_count
                to_potential.captured_upstream_econ_value += current_potential.captured_upstream_econ_value
                visited_edges.add((current_id, to_id))
                if all((in_edge.source_flow_node.island.unique_id, to_id) in visited_edges for in_edge in to_node.flow_from):
                    queue.append(to_node)

        # A cycle in the flow_to graph would leave some nodes never satisfying the all-inbound-edges-visited
        # condition. Min-cost flow with positive costs should be acyclic, so warn loudly if not.
        if processed_count < len(flow_lookup):
            logbook.warning(
                f"FE_UPSTREAM_POTENTIALS_INCOMPLETE processed={processed_count} of {len(flow_lookup)} nodes "
                f"(flow_to graph likely contains a cycle; some upstream potentials will be incomplete)"
            )

    def pre_process_flow_stream_downstream_potentials(
        self,
        flow_lookup: dict[int, IslandFlowNode],
        target_crossable_islands: set[int],
        potentials: dict[int, TargetStreamNodePotential],
    ) -> None:
        """Single O(V+E) upward pass bubbling capture/gather trunk values from capture leaves.

        Exact mirror of pre_process_flow_stream_upstream_potentials with to-edges/from-edges swapped:
        begins at every node with no outbound (flow_to) edges, traverses upward via flow_from, and
        accumulates the values of every node downstream of (and including) each node. A node becomes
        ready once all of its outbound edges have been recorded in visited_edges.
        """
        visited_edges: set[tuple[int, int]] = set()
        queue: deque[IslandFlowNode] = deque()
        for node in flow_lookup.values():
            if len(node.flow_to) == 0:
                queue.append(node)

        processed_count = 0
        while queue:
            current_node = queue.popleft()
            processed_count += 1
            current_id = current_node.island.unique_id
            current_potential = self._get_or_create_node_potential(potentials, current_id)
            self._accumulate_island_downstream(current_potential, current_node.island, target_crossable_islands)
            for edge in current_node.flow_from:
                from_node = edge.source_flow_node
                from_id = from_node.island.unique_id
                from_potential = self._get_or_create_node_potential(potentials, from_id)
                from_potential.gathered_downstream_army += current_potential.gathered_downstream_army
                from_potential.gathered_downstream_tile_count += current_potential.gathered_downstream_tile_count
                from_potential.gathered_downstream_city_count += current_potential.gathered_downstream_city_count
                from_potential.captured_downstream_target_army += current_potential.captured_downstream_target_army
                from_potential.captured_downstream_target_tile_count += current_potential.captured_downstream_target_tile_count
                from_potential.captured_downstream_target_city_count += current_potential.captured_downstream_target_city_count
                from_potential.captured_downstream_neut_army += current_potential.captured_downstream_neut_army
                from_potential.captured_downstream_neut_tile_count += current_potential.captured_downstream_neut_tile_count
                from_potential.captured_downstream_neut_city_count += current_potential.captured_downstream_neut_city_count
                from_potential.captured_downstream_econ_value += current_potential.captured_downstream_econ_value
                visited_edges.add((current_id, from_id))
                if all((out_edge.target_flow_node.island.unique_id, from_id) in visited_edges for out_edge in from_node.flow_to):
                    queue.append(from_node)

        if processed_count < len(flow_lookup):
            logbook.warning(
                f"FE_DOWNSTREAM_POTENTIALS_INCOMPLETE processed={processed_count} of {len(flow_lookup)} nodes "
                f"(flow_from graph likely contains a cycle; some downstream potentials will be incomplete)"
            )

    def _build_downstream_stream(
        self,
        start_node: IslandFlowNode,
        target_crossable_islands: set[int],
        flow_graph: IslandMaxFlowGraph,
        max_stream_size: int,
        border_pair: FlowBorderPairKey | None = None,
        node_potentials: dict[int, TargetStreamNodePotential] | None = None,
    ) -> tuple[list[IslandFlowNode], dict[int, TargetStreamNodePotential]]:
        """Build downstream traversal starting AT the target border node.

        start_node is the target half of a border pair; it is emitted first as the
        entry point into enemy/neutral territory, and the traversal then walks
        outward in priority-queue order (heuristic = econ_value / army_sum,
        higher is better).

        Two edge sources are considered from each visited node:
          1. flow_to edges produced by MinCostFlow — the "routed" downstream path.
          2. physical adjacency via island.border_islands — a fallback so that
             neutrals/enemies adjacent to the routed path (but not themselves
             receiving flow) still appear as capture targets. Without this, each
             border pair's capture count is capped at whatever MinCostFlow chose
             to route, starving the MCKP of capture items and leaving faraway
             friendly army (e.g. landlocked cave tiles) with no plan to fund.

        Flow edges and border_islands are both strictly tile-adjacent (the
        former via NetworkXFlowDirectionFinder.build_network_graph, the latter
        via TileIslandBuilder.debug_verify_all_islands). Because every newly
        added node is adjacent to at least one already-visited node, the stream
        preserves its "each tile is adjacent to a predecessor" invariant that
        downstream capture-plan materialization relies on.

        max_stream_size bounds traversal at the turn budget — capture entries
        beyond that are unusable in the MCKP anyway.
        """

        visited = {start_node.island.unique_id}
        stream = [start_node]

        # Priority queue: (-heuristic, island_id, sequence, node, source_kind, source_island_id, routed_flow_amount, heuristic)
        # Negative heuristic for max-heap behavior (higher = better)
        frontier = []
        frontier_sequence = 0

        flow_lookup = flow_graph.flow_node_lookup_by_island_no_neut
        # Trunk potentials are precomputed once per flow graph (two O(V+E) passes) and shared across
        # every border pair; nothing expensive happens per border pair here anymore.
        if node_potentials is None:
            node_potentials = self._get_or_compute_flow_stream_node_potentials(flow_graph, target_crossable_islands)
        downstream_potentials = node_potentials
        should_log_stream_diag = OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair)
        should_log_verbose_stream_diag = OUTPUT_KNAPSACK_TEST_REPRO_LOGS

        if should_log_stream_diag:
            logbook.warning(
                f"FE_DOWNSTREAM_STREAM_BEGIN {self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                f"start={self._diag_island_summary(start_node.island)} "
                f"flowTo={[f'{self._diag_island_anchor(edge.target_flow_node.island)}:{edge.edge_army}' for edge in start_node.flow_to]} "
                f"borders={[self._diag_island_summary(neighbor) for neighbor in start_node.island.border_islands]}"
            )

        def _format_frontier_snapshot() -> list[str]:
            snapshot: list[str] = []
            for neg_heuristic, frontier_island_id, frontier_seq, frontier_node, source_kind, source_island_id, source_routed_flow, source_heuristic in sorted(frontier):
                snapshot.append(
                    f"dest={self._diag_island_summary(frontier_node.island)}"
                    f":heur={-neg_heuristic:.4f}"
                    f":srcKind={source_kind}"
                    f":src={self._diag_island_id_anchor(source_island_id) if source_island_id != -1 else 'unknown'}"
                    f":routedFlow={source_routed_flow}"
                    f":pushSeq={frontier_seq}"
                )
            return snapshot

        def _enqueue_candidate(dest_node: IslandFlowNode, routed_flow_amount: int, source_node: IslandFlowNode, source_kind: str) -> None:
            dest_island = dest_node.island
            if dest_island.unique_id in visited:
                if should_log_stream_diag:
                    logbook.warning(
                        f"FE_DIAG_ORDER_DOWNSTREAM_SKIP_VISITED "
                        f"{self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                        f"start={self._diag_island_anchor(start_node.island)} dest={self._diag_island_summary(dest_island)}"
                    )
                return

            # Only include targets, neutrals, or target-crossable friendlies
            is_target = (dest_island.team == self.target_team or
                         dest_island.team == -1 or
                         dest_island.unique_id in target_crossable_islands)
            if not is_target:
                if should_log_stream_diag:
                    logbook.warning(
                        f"FE_DIAG_ORDER_DOWNSTREAM_SKIP_NOT_TARGET "
                        f"{self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                        f"start={self._diag_island_anchor(start_node.island)} dest={self._diag_island_summary(dest_island)}"
                    )
                return

            econ_value = self._calculate_island_econ_value(dest_island, target_crossable_islands)
            army_sum = max(self._get_island_army(dest_island), 1)  # Avoid division by zero
            downstream_potential = downstream_potentials.get(dest_island.unique_id)
            downstream_econ_value = 0.0 if downstream_potential is None else downstream_potential.captured_downstream_econ_value
            downstream_city_count = 0 if downstream_potential is None else downstream_potential.captured_downstream_target_city_count
            downstream_enemy_tile_count = 0 if downstream_potential is None else downstream_potential.captured_downstream_target_tile_count
            if routed_flow_amount > 0:
                heuristic = routed_flow_amount * 1000 + downstream_econ_value * 10 + downstream_city_count * 250 + downstream_enemy_tile_count
            else:
                heuristic = econ_value / army_sum + downstream_econ_value + downstream_city_count * 100 + downstream_enemy_tile_count * 0.5

            nonlocal frontier_sequence
            frontier_sequence += 1
            heapq.heappush(
                frontier,
                (-heuristic, dest_island.unique_id, frontier_sequence, dest_node, source_kind, source_node.island.unique_id, routed_flow_amount, heuristic),
            )
            if should_log_stream_diag and (routed_flow_amount > 0 or source_kind == 'flowless_border_adj'):
                logbook.warning(
                    f"FE_DIAG_ORDER_DOWNSTREAM_ENQUEUE {self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                    f"start={self._diag_island_anchor(start_node.island)} src={self._diag_island_summary(source_node.island)} sourceKind={source_kind} "
                    f"dest={self._diag_island_summary(dest_island)} heuristic={heuristic:.4f} "
                    f"econ={econ_value:.2f} downstreamEcon={downstream_econ_value:.2f} downstreamCities={downstream_city_count} "
                    f"downstreamEnemyTiles={downstream_enemy_tile_count} army={army_sum} routedFlow={routed_flow_amount} frontierSize={len(frontier)}"
                )

        def _enqueue_downstream(node: IslandFlowNode) -> None:
            if should_log_stream_diag and (node is start_node or node.flow_to):
                logbook.warning(
                    f"FE_DOWNSTREAM_EXPAND {self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                    f"node={self._diag_island_summary(node.island)} "
                    f"flowTo={[f'{self._diag_island_anchor(edge.target_flow_node.island)}:{edge.edge_army}' for edge in node.flow_to]} "
                    f"borders={[self._diag_island_summary(neighbor) for neighbor in node.island.border_islands]}"
                )
            # 1) Routed flow_to edges (preferred: preserves prior behavior for
            #    pairs where MinCostFlow already routed into neutrals).
            routed_destination_ids: set[int] = set()
            for edge in node.flow_to:
                routed_destination_ids.add(edge.target_flow_node.island.unique_id)
                _enqueue_candidate(edge.target_flow_node, edge.edge_army, node, 'flow_to')
            # 2) Physical-adjacency fallback: include neutral/enemy neighbors
            #    that MinCostFlow did not route to. Dedup via `visited` prevents
            #    doubling of candidates already enqueued through flow_to.
            fallback_source_kind = 'border_adj' if routed_destination_ids else 'flowless_border_adj'
            for neighbor_island in node.island.border_islands:
                if neighbor_island.unique_id in visited:
                    continue
                if neighbor_island.unique_id in routed_destination_ids:
                    continue
                neighbor_node = flow_lookup.get(neighbor_island.unique_id)
                if neighbor_node is None:
                    continue
                _enqueue_candidate(neighbor_node, 0, node, fallback_source_kind)
            if should_log_verbose_stream_diag:
                logbook.warning(
                    f"FE_DIAG_ORDER_DOWNSTREAM_FRONTIER {self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                    f"afterExpand={self._diag_island_summary(node.island)} frontier={_format_frontier_snapshot()}"
                )

        if should_log_stream_diag:
            econ_val = self._calculate_island_econ_value(start_node.island, target_crossable_islands)
            logbook.warning(
                f'DOWNSTREAM_PQ start node={self._diag_island_anchor(start_node.island)}({start_node.island!r}) '
                f'econ={econ_val:.1f} army={self._get_island_army(start_node.island)}'
            )

        _enqueue_downstream(start_node)

        while frontier and len(stream) < max_stream_size:
                _, _, pop_enqueue_sequence, current_node, pop_source_kind, pop_source_island_id, pop_routed_flow, pop_enqueue_heuristic = heapq.heappop(frontier)
                current_island = current_node.island
                if current_island.unique_id in visited:
                    if should_log_stream_diag:
                        logbook.warning(
                            f"FE_DIAG_ORDER_DOWNSTREAM_POP_SKIP_VISITED {self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                            f"start={self._diag_island_anchor(start_node.island)} "
                            f"selected={self._diag_island_summary(current_island)}"
                        )
                    continue
                visited.add(current_island.unique_id)

                stream.append(current_node)
                if should_log_stream_diag and (pop_routed_flow > 0 or pop_source_kind == 'flowless_border_adj'):
                    logbook.warning(
                        f"FE_DIAG_ORDER_DOWNSTREAM_POP {self._diag_border_pair_anchor(border_pair) if border_pair is not None else 'unknown'} "
                        f"start={self._diag_island_anchor(start_node.island)} "
                        f"selected={self._diag_island_summary(current_island)} sourceKind={pop_source_kind} "
                        f"source={self._diag_island_id_anchor(pop_source_island_id) if pop_source_island_id != -1 else 'unknown'} "
                        f"routedFlow={pop_routed_flow} enqueueHeuristic={pop_enqueue_heuristic:.4f} enqueueSeq={pop_enqueue_sequence} "
                        f"stream={[self._diag_island_anchor(n.island) for n in stream]}"
                        f"{' remainingFrontier=' + str(_format_frontier_snapshot()) if should_log_verbose_stream_diag else ''}"
                    )

                if should_log_stream_diag:
                    econ_val = self._calculate_island_econ_value(current_island, target_crossable_islands)
                    logbook.warning(
                        f'DOWNSTREAM_PQ node={self._diag_island_anchor(current_island)}({current_island!r}) '
                        f'heuristic={econ_val / max(self._get_island_army(current_island), 1):.4f} '
                        f'econ={econ_val:.1f} army={self._get_island_army(current_island)}'
                    )

                _enqueue_downstream(current_node)

        return stream, downstream_potentials

    def _calculate_island_econ_value(self, island: TileIsland, target_crossable_islands: set[int]) -> float:
        """Calculate total econ value for an island."""
        island_id = island.unique_id
        memoized = self._island_econ_value_memo.get(island_id)
        if memoized is not None:
            return memoized

        is_crossing = island_id in target_crossable_islands

        if is_crossing:
            self._island_econ_value_memo[island_id] = 0.0
            return 0.0
        elif island.team == -1:
            # Neutral island: 1.0 per tile
            base_value = island.tile_count * 1.0
        elif island.team == self.target_team:
            # Enemy island: value per tile
            base_value = island.tile_count * ITERATIVE_EXPANSION_EN_CAP_VAL
        else:
            self._island_econ_value_memo[island_id] = 0.0
            return 0.0

        if self.bonus_capture_point_matrix is not None:
            for tile in island.tile_set:
                base_value += self.bonus_capture_point_matrix.raw[tile.tile_index]

        self._island_econ_value_memo[island_id] = base_value
        return base_value

    def _preprocess_flow_stream_tilecounts(
        self,
        stream_data: BorderPairStreamPotential,
        border_pair: FlowBorderPairKey
    ) -> tuple[list[FlowStreamIslandContribution], list[FlowStreamIslandContribution]]:
        """
        Phase 1.5: Compute stream ordering metadata.

        Returns (friendly_contributions, target_contributions) ordered by preference.
        """
        friendly_stream = stream_data.friendly_stream
        target_stream = stream_data.target_stream

        # Build friendly contributions with gather-focused heuristics
        friendly_contributions = self._compute_friendly_contributions(friendly_stream)

        # Build target contributions with capture-focused heuristics
        target_contributions = self._compute_target_contributions(target_stream, stream_data.target_node_potentials)

        # Friendly contributions: sort by preference (higher army-per-tile first)
        friendly_contributions.sort(key=lambda x: x.sort_score, reverse=True)
        # Target contributions: preserve physical path order from _build_downstream_stream.
        # Sorting by value here would reorder mandatory traversal nodes (e.g. neutrals
        # sitting between the friendly border and the first enemy tile) after high-value
        # enemy tiles, producing impossible capture plans.

        return friendly_contributions, target_contributions

    def _compute_friendly_contributions(
        self,
        friendly_stream: list[IslandFlowNode]
    ) -> list[FlowStreamIslandContribution]:
        """Compute friendly-side contributions with gather-focused heuristics"""
        contributions = []

        for node in friendly_stream:
            # Calculate gatherable army / committed tiles ratio
            army_amount = self._get_friendly_island_supply_army(node.island)
            tile_count = node.island.tile_count

            # Effective ratio: gatherable_army / committed_tiles
            if tile_count > 0:
                effective_ratio = army_amount / tile_count
            else:
                effective_ratio = 0.0

            # Use flow magnitude as tie-breaker
            flow_magnitude = sum(edge.edge_army for edge in node.flow_to)

            # Sort score combines ratio and flow magnitude
            sort_score = effective_ratio * 1000 + flow_magnitude * 0.1

            contribution = FlowStreamIslandContribution(
                island_id=node.island.unique_id,
                is_friendly=True,
                flow_node=node,
                tile_count=tile_count,
                army_amount=army_amount,
                marginal_flow=int(flow_magnitude),
                sort_score=sort_score,
                is_crossing=False
            )
            contributions.append(contribution)

        return contributions

    def _get_friendly_island_supply_army(self, island: TileIsland) -> int:
        island_id = island.unique_id
        memoized = self._friendly_island_supply_army_memo.get(island_id)
        if memoized is not None:
            return memoized
        army_amount = sum(self._get_tile_army(tile) for tile in island.tile_set)
        if self.negative_tiles is not None:
            army_amount -= sum(self._get_tile_army(tile) for tile in island.tile_set if self._is_hard_negative_tile(tile))
        self._friendly_island_supply_army_memo[island_id] = army_amount
        return army_amount

    def _get_friendly_tile_gather_contribution(self, tile: Tile) -> int:
        tile_index = tile.tile_index
        memoized = self._friendly_tile_gather_contribution_memo.get(tile_index)
        if memoized is not None:
            return memoized
        if self._is_hard_negative_tile(tile):
            contribution = 0
        # Tests/test_Expansion.py::test_should_gather_general_into_column_pocket_at_turn_94
        # Only tiles owned by the searching player can deliver army to the border: we can
        # never move another (teammate) player's army, so their tiles contribute nothing
        # to a gather even though they sit on the friendly flow stream.
        elif tile.player != self.friendlyGeneral.player:
            contribution = 0
        else:
            contribution = self._get_tile_army(tile) - 1
        self._friendly_tile_gather_contribution_memo[tile_index] = contribution
        return contribution

    # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget_continuous:
    # lookup generation evaluates the same friendly islands once per border pair. These per-island
    # aggregate memos are pure recomputation caches for the fixed inputs of one evaluation; they are
    # cleared with the tile-level memo in get_expansion_options/reset_for_turn.
    def _get_friendly_island_gather_tile_contributions_reversed(self, island: TileIsland) -> tuple[tuple[Tile, int], ...]:
        island_id = island.unique_id
        memoized = self._friendly_island_gather_tile_contributions_memo.get(island_id)
        if memoized is not None:
            return memoized
        contributions = tuple(
            (tile, self._get_friendly_tile_gather_contribution(tile))
            for tile in reversed(island.tiles_by_army)
        )
        self._friendly_island_gather_tile_contributions_memo[island_id] = contributions
        return contributions

    def _get_friendly_island_low_army_tile_count(self, island: TileIsland) -> int:
        island_id = island.unique_id
        memoized = self._friendly_island_low_army_tile_count_memo.get(island_id)
        if memoized is not None:
            return memoized
        count = sum(1 for tile in island.tile_set if self._get_tile_army(tile) <= 1)
        self._friendly_island_low_army_tile_count_memo[island_id] = count
        return count

    def _friendly_island_has_player_tile(self, island: TileIsland, player: int) -> bool:
        key = (island.unique_id, player)
        memoized = self._friendly_island_has_player_tile_memo.get(key)
        if memoized is not None:
            return memoized
        has_player_tile = any(tile.player == player for tile in island.tile_set)
        self._friendly_island_has_player_tile_memo[key] = has_player_tile
        return has_player_tile

    def _is_hard_negative_tile(self, tile: Tile) -> bool:
        if self.negative_tiles is None or tile not in self.negative_tiles:
            return False
        tile_index = tile.tile_index
        memoized = self._hard_negative_tile_memo.get(tile_index)
        if memoized is not None:
            return memoized
        is_hard_negative = self._is_blocking_tile_reserved_from_expansion(tile)
        self._hard_negative_tile_memo[tile_index] = is_hard_negative
        return is_hard_negative

    def _is_blocking_tile_reserved_from_expansion(self, tile: Tile) -> bool:
        # Offensive-micro sources are hard reservations: a soft ThreatBlockInfo
        # below MIN_BLOCK_RESERVE_ARMY must not free the stack for ordinary FE.
        if tile in self.offensive_micro_sources:
            return True
        # Tests/test_ArmyInterception.py::test_should_delay_a_move_to_guarantee_intercept
        # (live 1DYwJ6vgp t337): a tile pinned by blocking_tile_info with a real
        # reserve cannot be an expansion source - a blocking tile moved whole off
        # its reservation (the a57 on 15,11 was spent on an EXP punch through an
        # unblocked destination while it was supposed to hold the 15,12 approach
        # and cover the enemy's commit tiles). Sub-threshold reserves stay free:
        # the BotDefense split funnel and offenseNegativeTileSet treat
        # < MIN_BLOCK_RESERVE_ARMY the same way (cannot justify holding).
        if not self.threat_blocking_tiles:
            return True
        block_info = self.threat_blocking_tiles.get(tile, None)
        return block_info is None or block_info.amount_needed_to_block >= MIN_BLOCK_RESERVE_ARMY

    def _get_hard_negative_tiles(self) -> TileSet | None:
        if self.negative_tiles is None:
            return None
        if not self.threat_blocking_tiles:
            return self.negative_tiles
        return set(tile for tile in self.negative_tiles if self._is_blocking_tile_reserved_from_expansion(tile))

    def _compute_target_contributions(
        self,
        target_stream: list[IslandFlowNode],
        target_node_potentials: dict[int, TargetStreamNodePotential] | None = None,
    ) -> list[FlowStreamIslandContribution]:
        """Compute target-side contributions with capture-focused heuristics"""
        contributions = []

        for node in target_stream:
            is_crossing = (node.island.team == self.team and
                          node.island.unique_id in self._target_crossable_cache)

            # Calculate capture cost and value
            army_cost = self._get_island_army(node.island) if not is_crossing else 0  # Crossing nodes have no direct capture cost
            tile_count = node.island.tile_count

            # Heuristic score: prefer lower army-per-tile and better downstream potential
            if tile_count > 0:
                army_per_tile = army_cost / tile_count
            else:
                army_per_tile = float('inf')

            # Lower army_per_tile is better (invert for sorting)
            cost_score = 1.0 / max(0.1, army_per_tile)  # army_per_tile + 1.0 is how it was before max(0.1, ...)? why?

            # Use the same econ capture values as the rest of the codebase:
            #   enemy tile cap = ITERATIVE_EXPANSION_EN_CAP_VAL (2.2)
            #   neutral tile cap = 1.0
            #   crossing (friendly, no capture cost) = 0.0
            if is_crossing:
                type_bonus = 0.0
            elif node.island.team == self.target_team:
                type_bonus = ITERATIVE_EXPANSION_EN_CAP_VAL
            else:
                type_bonus = 1.0

            # Flow magnitude represents downstream continuation potential
            flow_magnitude = sum(edge.edge_army for edge in node.flow_to)
            node_potential = None if target_node_potentials is None else target_node_potentials.get(node.island.unique_id)
            if node_potential is None:
                downstream_econ_potential = 0.0
                downstream_enemy_tile_potential = 0
                downstream_enemy_city_potential = 0
                downstream_capture_army_potential = 0
                downstream_enemy_army_potential = 0
            else:
                downstream_econ_potential = node_potential.captured_downstream_econ_value
                downstream_enemy_tile_potential = node_potential.captured_downstream_target_tile_count
                downstream_enemy_city_potential = node_potential.captured_downstream_target_city_count
                # Total army needed to capture everything downstream = defender army + 1 per tile, for both enemy and neutral land
                downstream_capture_army_potential = (
                    node_potential.captured_downstream_target_army
                    + node_potential.captured_downstream_target_tile_count
                    + node_potential.captured_downstream_neut_army
                    + node_potential.captured_downstream_neut_tile_count
                )
                downstream_enemy_army_potential = node_potential.captured_downstream_target_army

            # cost_score in [0, 1]; type_bonus separates enemy (2.2) from neutral (1.0)
            # and neutral from crossing (0.0) regardless of cost_score
            sort_score = cost_score + type_bonus + flow_magnitude * 0.1 + downstream_econ_potential + downstream_enemy_city_potential * 50 + downstream_enemy_tile_potential * 0.25

            contribution = FlowStreamIslandContribution(
                island_id=node.island.unique_id,
                is_friendly=is_crossing,  # Only true for crossing nodes
                flow_node=node,
                tile_count=tile_count,
                army_amount=army_cost,
                marginal_flow=int(flow_magnitude),
                sort_score=sort_score,
                is_crossing=is_crossing,
                downstream_econ_potential=downstream_econ_potential,
                downstream_enemy_tile_potential=downstream_enemy_tile_potential,
                downstream_enemy_city_potential=downstream_enemy_city_potential,
                downstream_capture_army_potential=downstream_capture_army_potential,
                downstream_enemy_army_potential=downstream_enemy_army_potential,
            )
            contributions.append(contribution)

        return contributions

    def _process_flow_into_flow_army_turns(
        self,
        border_pairs: list[FlowBorderPairKey],
        flow_graph: IslandMaxFlowGraph,
        target_crossable_islands: set[int],
        turn_budget: int,
    ) -> list[FlowArmyTurnsLookupTable]:
        """
        Phase 2: Build per-border gather/capture lookup tables.

        This is the main Step 1 from the prompt, clarified.
        """
        lookup_tables = []

        if self.log_debug:
            logbook.warning(
                f"FE_PHASE2_DIAG_ENTRY log_debug={self.log_debug} borderPairCount={len(border_pairs)} "
                f"pairs={[self._diag_border_pair_anchor(pair) + ':diag' + str(self._is_diag_border_pair(pair)) for pair in border_pairs]}"
            )

        # Single O(V+E) precompute of all per-island trunk gather/capture potentials, shared across
        # every border pair below (replaces the old per-border-pair BFS/DFS reachability computation).
        node_potentials = self._get_or_compute_flow_stream_node_potentials(flow_graph, target_crossable_islands)

        with self.perf_timer.begin_move_event("FE_PHASE2_BUILD_STREAM_DATA"):
            stream_data_by_border_pair: list[tuple[FlowBorderPairKey, ArmyFlowExpanderV2.BorderPairStreamPotential]] = []
            for border_pair in border_pairs:
                stream_data = self._build_border_pair_stream_data(border_pair, flow_graph, target_crossable_islands, turn_budget, node_potentials)
                if stream_data is None:
                    if self.log_debug:
                        logbook.warning(f"FE_BORDER_PAIR_FILTERED bc no stream data friendly_id={border_pair.friendly_island_id} target_id={border_pair.target_island_id}")
                    continue
                if self.log_debug and SHOULD_LOG_BORDER_PAIR_STREAM_DATA_VERBOSE:
                    logbook.warning(f"FE_BORDER_PAIR_ACCEPTED friendly_id={border_pair.friendly_island_id} target_id={border_pair.target_island_id} gather_potential={stream_data.gather_turns_potential}")
                stream_data_by_border_pair.append((border_pair, stream_data))

        with self.perf_timer.begin_move_event("FE_PHASE2_SORT_STREAM_DATA"):
            stream_data_by_border_pair.sort(
                key=lambda item: item[1].gather_turns_potential / max(sum(node.island.tile_count for node in item[1].target_stream), 1)
            )
        if self.log_debug:
            logbook.info(
                f"FE_PHASE2_BORDER_PAIR_SORTED pairs="
                f"{[(self._diag_border_pair_anchor(pair), stream_data.gather_turns_potential, sum(node.island.tile_count for node in stream_data.target_stream)) for pair, stream_data in stream_data_by_border_pair]}"
            )

        with self.perf_timer.begin_move_event("FE_PHASE2_BUILD_LOOKUP_TABLES"):
            # NOTE THAT WHILE IT MAY LOOK LIKE ALL BORDER PAIRS BORDERING THE SAME CAPTURE FULL ISLAND ARE THE SAME (because they contain the same tiles),
            #  THE ACTUAL ORDER THAT THEY ARE STORED IN THE LIST IS DIFFERENT BECAUSE OF THE DIFFERENT ENTRY POINT. SO THEY CANNOT SIMPLY BE SHARED COMPLETELY
            #  AS AN OPTIMIZATION SINCE THE ENTRY POINT IS IMPORTANT FOR FLOWING TO THE MOST EFFECTIVE ARMY USE PLACES FIRST.
            for border_pair, stream_data in stream_data_by_border_pair:
                diag_relevant = self.log_debug and self._is_diag_border_pair(border_pair, stream_data)

                # Get ordered contributions for this border pair
                friendly_contribs, target_contribs = self._preprocess_flow_stream_tilecounts(stream_data, border_pair)
                if diag_relevant:
                    logbook.warning(
                        f"FE_DIAG_STREAM {self._diag_border_pair_anchor(border_pair)}: "
                        f"friendlyStream={[self._diag_island_summary(n.island) for n in stream_data.friendly_stream]} "
                        f"targetStream={[self._diag_island_summary(n.island) for n in stream_data.target_stream]} "
                        f"targetContribs={[self._diag_contribution_summary(c) for c in target_contribs]}"
                    )

                # Generate capture lookup table
                capture_lookup = self._generate_capture_lookup_table(
                    border_pair, target_contribs, stream_data, turn_budget, prio_mat=self.bonus_capture_point_matrix
                )

                # Generate gather lookup table
                gather_lookup = self._generate_gather_lookup_table(
                    border_pair, friendly_contribs, stream_data, turn_budget
                )

                # Build prefix tables (best entries up to each turn)
                best_capture_prefix = self._build_prefix_table(capture_lookup)
                best_gather_prefix = self._build_prefix_table(gather_lookup)

                lookup_table = FlowArmyTurnsLookupTable(
                    border_pair=border_pair,
                    capture_entries_by_turn=capture_lookup,
                    gather_entries_by_turn=gather_lookup,
                    best_capture_entries_prefix=best_capture_prefix,
                    best_gather_entries_prefix=best_gather_prefix,
                    enriched_capture_entries=[],  # Will be filled in Phase 3
                )

                lookup_tables.append(lookup_table)
                if diag_relevant:
                    logbook.warning(
                        f"FE_DIAG_LOOKUP {self._diag_border_pair_anchor(border_pair)}: "
                        f"captureEntries={[self._diag_entry_summary(e) for e in capture_lookup if e is not None and e.turns <= 10]} "
                        f"gatherEntries={[self._diag_entry_summary(e) for e in gather_lookup if e is not None and e.turns <= 10]}"
                    )

                if self.log_debug:
                    logbook.info(f"Generated lookup table for border pair {self._diag_border_pair_anchor(border_pair)}: "
                                 f"capture_entries={len([e for e in capture_lookup if e is not None])}, "
                                 f"gather_entries={len([e for e in gather_lookup if e is not None])}")

        return lookup_tables

    def _is_diag_border_pair(
            self,
            border_pair: FlowBorderPairKey,
            stream_data: BorderPairStreamPotential | None = None
    ) -> bool:
        if border_pair is None:
            return False
        # Only check DIAG constants when debug logging is enabled
        if not self.log_debug:
            return False
        if (border_pair.friendly_island_id, border_pair.target_island_id) in DIAG_BORDER_PAIR_ISLAND_IDS:
            return True
        if DIAG_BORDER_PAIR_ANCHORS:
            return self._diag_border_pair_anchor(border_pair) in DIAG_BORDER_PAIR_ANCHORS
        if DIAG_BORDER_PAIR_TILE_COORDS and self.island_builder is not None:
            # Use tile_island_lookup for O(1) lookup instead of scanning all islands
            friendly_island = self.island_builder.tile_islands_by_unique_id.get(border_pair.friendly_island_id)
            target_island = self.island_builder.tile_islands_by_unique_id.get(border_pair.target_island_id)
            if friendly_island is None or target_island is None:
                return False
            for friendly_tile in friendly_island.tile_set:
                for target_tile in target_island.tile_set:
                    if (friendly_tile.x, friendly_tile.y, target_tile.x, target_tile.y) in DIAG_BORDER_PAIR_TILE_COORDS:
                        return True
        return False

    def _diag_tile_team(self, tile) -> int:
        if tile.player < 0:
            return -1
        return self.map.team_ids_by_player_index[tile.player]

    def _diag_island_summary(self, island) -> str:
        return (
            f"{self._diag_island_anchor(island)}:team{island.team}:tc{island.tile_count}:army{island.sum_army}:"
            f"{sorted((t.x, t.y) for t in island.tile_set)}"
        )

    def _diag_island_anchor(self, island) -> str:
        tile = island.tiles_by_army[0]
        return f"{island.unique_id}@({tile.x},{tile.y})"

    def _diag_border_pair_anchor(self, border_pair: FlowBorderPairKey) -> str:
        return f"{self._diag_island_id_anchor(border_pair.friendly_island_id)}->{self._diag_island_id_anchor(border_pair.target_island_id)}"

    def _diag_island_id_anchor(self, island_id: int) -> str:
        if self.island_builder is None:
            return str(island_id)
        return self._diag_island_anchor(self.island_builder.tile_islands_by_unique_id[island_id])

    def _diag_contribution_summary(self, contribution: FlowStreamIslandContribution) -> str:
        return (
            f"{self._diag_island_anchor(contribution.flow_node.island)}:friendly{contribution.is_friendly}:cross{contribution.is_crossing}:"
            f"tiles{contribution.tile_count}:army{contribution.army_amount}:score{contribution.sort_score:.3f}:"
            f"downstreamEcon{contribution.downstream_econ_potential:.2f}:downstreamCities{contribution.downstream_enemy_city_potential}:"
            f"downstreamEnemyTiles{contribution.downstream_enemy_tile_potential}:downstreamEnemyArmy{contribution.downstream_enemy_army_potential}"
        )

    def _diag_entry_summary(self, entry: FlowTurnsEntry) -> str:
        return (
            f"t{entry.turns}:req{entry.required_army}:econ{entry.econ_value:.2f}:gath{entry.gathered_army}:"
            f"targets{[self._diag_island_anchor(n.island) for n in entry.included_target_flow_nodes]}:"
            f"friends{[self._diag_island_anchor(n.island) for n in entry.included_friendly_flow_nodes]}:"
            f"incT{entry.incomplete_target_island_id}/{entry.incomplete_target_tile_count}:"
            f"incF{entry.incomplete_friendly_island_id}/{entry.incomplete_friendly_tile_count}"
        )

    def _generate_capture_lookup_table(
        self,
        border_pair: FlowBorderPairKey,
        target_contributions: list[FlowStreamIslandContribution],
        stream_data: BorderPairStreamPotential,
        turn_budget: int,
        prio_mat: MapMatrixInterface[float] | None = None,
    ) -> list[FlowTurnsEntry | None]:
        """
        Generate capture lookup table for a border pair.

        Parameters:
            border_pair (FlowBorderPairKey): The border pair for which to generate the lookup table.
            target_contributions (list[FlowStreamIslandContribution]): Contributions from target islands.
            stream_data (BorderPairStreamPotential): Stream data containing island information.

        Returns:
            list[FlowTurnsEntry | None]: The generated capture lookup table.
        """
        # Start with the border crossing (turn 0 = border state, turn 1 = first target island)
        max_turns = turn_budget
        lookup: typing.List[FlowTurnsEntry | None] = [None] * (max_turns + 1)

        current_turn = 0
        current_army_cost = 0
        current_econ_value = 0.0
        current_army_remaining = 0
        current_gathered_army = 0
        included_target_nodes = []
        included_friendly_nodes = []
        incomplete_friendly_island_id = None
        incomplete_friendly_tile_count = 0
        current_enemy_captures = 0

        # Turn 0 represents the initial border state (no capture yet)
        lookup[0] = FlowTurnsEntry(
            turns=0,
            required_army=0,
            econ_value=0.0,
            army_remaining=0,
            gathered_army=0,
            included_friendly_flow_nodes=tuple(),
            included_target_flow_nodes=tuple(),
            incomplete_friendly_island_id=None,
            incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None,
            incomplete_target_tile_count=0
        )

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
        # Track the concrete prefix of tiles this capture commits to (the
        # frontier island plus every processed target tile) so that
        # speculative fog-predicted cities can be gated on being reached
        # through an already-captured, safe approach.
        prefix_tiles: typing.Set[Tile] = set()
        friendly_node = stream_data.friendly_node
        if friendly_node is not None:
            prefix_tiles.update(friendly_node.island.tile_set)
        predicted_city_reserve = 0

        # Process target contributions in order
        for contrib in target_contributions:
            node = contrib.flow_node
            island = node.island

            # Add this island to the capture plan
            included_target_nodes.append(node)

            i = 0
            for tile in island.tiles_by_army:
                current_turn += 1
                if current_turn > max_turns:
                    break
                i += 1

                speculative_city = is_speculative_predicted_city(tile)
                unconfirmed_city = is_undiscovered_predicted_city(tile)
                if unconfirmed_city:
                    # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
                    # A contest against an undiscovered isTempFogPrediction city
                    # is only allowed through an approach that is already inside
                    # this capture's concrete prefix AND still has alternate
                    # same-team targets nearby; otherwise the whole lookup is
                    # rejected back to the last safe entry (earlier scouting /
                    # prefix captures are preserved).
                    # UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests.test_shouldnt_flow_through_unconfirmed_wall_break_into_predicted_enemy_city
                    # The same approach gate applies to any undiscovered
                    # player-owned predicted city (is_undiscovered_predicted_city):
                    # a wall-break-predicted city whose enemy ownership was
                    # confirmed only from the enemy side (emergence/fog-land
                    # resolution) is not proven reachable from our side.
                    # get_safe_predicted_city_approaches still allows fog
                    # approaches whose connected region contains observed
                    # enemy land - a real wall break we have proof of - and
                    # only blocks approaches surrounded by unobserved fog.
                    safe_approaches = get_safe_predicted_city_approaches(self.map, tile)
                    viable_approaches = set(tile.movable) & safe_approaches & prefix_tiles
                    if len(viable_approaches) == 0:
                        logbook.info(
                            f"FE_PREDICTED_CITY_REJECT turn={self.map.turn} city={tile.x},{tile.y} "
                            f"reason=no_alternative_targets reserve={PREDICTED_CITY_ARMY_RESERVE} "
                            f"safeApproaches={sorted((t.x, t.y) for t in safe_approaches)} "
                            f"prefixApproaches={sorted((t.x, t.y) for t in set(tile.movable) & prefix_tiles)}")
                        return lookup
                    predicted_city_reserve = max(predicted_city_reserve, get_predicted_city_army_reserve(tile))

                if contrib.is_crossing:
                    # Target-crossable friendly island: only turn cost, no econ value
                    current_army_cost -= self._get_tile_army(tile)
                else:
                    priority_value = 0.0
                    if prio_mat is not None:
                        priority_value = prio_mat.raw[tile.tile_index]
                        current_econ_value += priority_value
                    # Regular capture (enemy or neutral)
                    current_army_cost += self._get_tile_army(tile)
                    # Tests/test_Expansion.py::ExpansionTests.test_should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s:
                    # count each turn spent capturing enemy land (any non-neutral, non-friendly
                    # team - target team or any enemy team in FFA) so freed-turn pricing never
                    # taxes enemy-capture turns as excess/wasted turns.
                    if island.team != -1 and island.team != self.team:
                        current_enemy_captures += 1

                    if island.team == self.target_team:
                        # Enemy island capture
                        # UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests.test_shouldnt_flow_through_unconfirmed_wall_break_into_predicted_enemy_city
                        # Enemy cities keep growing +1 per 2 turns while the
                        # route walks to them, so a flow may only count the
                        # capture when it can still pay the grown defense:
                        # charge half the number of moves used to reach the
                        # city on top of its current army. The gather-side half
                        # of the same growth window is already charged by
                        # _get_effective_gathered_army_for_capture_entry.
                        if tile.isCity:
                            current_army_cost += current_turn // 2
                        base_capture_value = ITERATIVE_EXPANSION_EN_CAP_VAL
                    else:
                        # Neutral island capture
                        base_capture_value = 1.0
                    current_econ_value += base_capture_value
                    if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                        logbook.warning(
                            f"FE_PRIORITY_CAPTURE_TILE {self._diag_border_pair_anchor(border_pair)} "
                            f"turn={current_turn} tile={tile.x},{tile.y} idx={tile.tile_index} "
                            f"island={self._diag_island_anchor(island)} "
                            f"team={island.team} army={self._get_tile_army(tile)} "
                            f"priority={priority_value:.4f} base={base_capture_value:.4f} "
                            f"runningEcon={current_econ_value:.4f}")

                # Create entry for this exact turn count if within bounds
                # required_army = sum(defender_armies) + tiles_traversed + 1
                # Each tile traversed costs 1 army (left behind on source/intermediate tile),
                # and the final capture requires arriving with strictly more than the defender
                # (generals.io rule: attacker wins only if attacker > defender, so need +1).
                # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
                # predicted_city_reserve is a feasibility cushion added once a
                # speculative fog-predicted city entered the prefix; it is not
                # destroyed army and does not accumulate per city.
                base_required_army = current_army_cost + current_turn
                required_army_for_entry = base_required_army + predicted_city_reserve
                if speculative_city:
                    logbook.info(
                        f"FE_PREDICTED_CITY_RESERVE turn={self.map.turn} city={tile.x},{tile.y} "
                        f"reserve={predicted_city_reserve} base={base_required_army} "
                        f"final={required_army_for_entry}")
                lookup[current_turn] = FlowTurnsEntry(
                    turns=current_turn,
                    required_army=required_army_for_entry,
                    econ_value=current_econ_value,
                    army_remaining=current_army_remaining,
                    gathered_army=current_gathered_army,
                    included_friendly_flow_nodes=tuple(included_friendly_nodes),
                    included_target_flow_nodes=tuple(included_target_nodes),
                    incomplete_friendly_island_id=incomplete_friendly_island_id,
                    incomplete_friendly_tile_count=incomplete_friendly_tile_count,
                    incomplete_target_island_id=island.unique_id if island.tile_count > i else None,
                    incomplete_target_tile_count=island.tile_count - i,
                    enemy_captures=current_enemy_captures
                )
                if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                    logbook.info(f"CAPTURES: {self._diag_border_pair_anchor(border_pair)}  (cur {self._diag_island_anchor(island)}) - Adding capture entry @{tile} for turn {current_turn} with econ value {current_econ_value:.2f}, army cost {current_army_cost}, "
                                 f"army remaining {current_army_remaining}, gathered army {current_gathered_army}, required army {required_army_for_entry}, incomplete {lookup[current_turn].incomplete_target_tile_count}")
                prefix_tiles.add(tile)

            if current_turn > max_turns:
                break

        return lookup

    def _generate_gather_lookup_table(
        self,
        border_pair: FlowBorderPairKey,
        friendly_contributions: list[FlowStreamIslandContribution],
        stream_data: BorderPairStreamPotential,
        turn_budget: int,
    ) -> list[FlowTurnsEntry | None]:
        """
        Generate gather lookup table for a border pair.

        Processes tiles individually (like _generate_capture_lookup_table) to support
        partial gathers - gathering from only some tiles of an island rather than
        the entire island at once.
        """
        max_turns = turn_budget
        lookup: typing.List[FlowTurnsEntry | None] = [None] * (max_turns + 1)

        # Turn 0 represents the initial border state
        lookup[0] = FlowTurnsEntry(
            turns=0,
            required_army=0,
            econ_value=0.0,
            army_remaining=0,
            gathered_army=0,
            included_friendly_flow_nodes=tuple(),
            included_target_flow_nodes=tuple(),
            incomplete_friendly_island_id=None,
            incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None,
            incomplete_target_tile_count=0
        )

        friendlyContributionsByIslandId = {}
        for contribution in friendly_contributions:
            friendlyContributionsByIslandId[contribution.island_id] = contribution

        as_player = self.friendlyGeneral.player

        # Compute path-depth for each friendly island via BFS from the border node through
        # flow_from edges (upstream direction).  Depth = cumulative tile_count of islands
        # traversed on the shortest path from the border island to this island, INCLUDING
        # this island's own tile_count.  So traversal_cost = depth - island.tile_count.
        # Army contribution per island = island.sum_army - traversal_cost.
        friendly_node: IslandFlowNode = stream_data.friendly_node  # friendly border pair node

        # TODO priority queue this shit probably so we can pull the highest gather/turn shit first even if it pulls through a "1" army island or something.
        if friendly_node is None:
            raise ValueError("Friendly node not found in stream data")

        def _get_gather_queue_priority(node: IslandFlowNode, depth: int) -> float:
            contribution = friendlyContributionsByIslandId.get(node.island.unique_id, None)
            if contribution is None:
                return 0.0
            return contribution.sort_score / max(depth + 1, 1)

        # The heap tuple carries (neg priority, depth, island id, push sequence,
        # friendly-1s-traversed count, node, parent node). The parent is stored in the tuple
        # rather than a side dict because the same island can be enqueued from multiple
        # parents before being visited; whichever push tuple wins the pop determines the
        # authoritative ancestor path for that island's gather entries.
        bfs_queue: list[tuple[float, int, int, int, int, IslandFlowNode, IslandFlowNode | None]] = []
        bfs_sequence = 1
        initial_depth = friendly_node.island.tile_count - 1
        heapq.heappush(
            bfs_queue,
            (-_get_gather_queue_priority(friendly_node, initial_depth), initial_depth, friendly_node.island.unique_id, bfs_sequence, 0, friendly_node, None)
        )
        bfs_visited: set[int] = set()
        # Authoritative BFS parent for each visited island (border <- node direction),
        # taken from the push tuple that won the pop. Used to reconstruct ancestor chains.
        bfs_parent: dict[int, IslandFlowNode] = {}
        # path_contrib_prefix[iid] = sum of gather contributions along the ancestor path
        # border -> ... -> this island, including all of this island's own tiles.
        path_contrib_prefix: dict[int, int] = {}
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_expand_sanely_till_end_of_round:
        # track the dominant contributing army pool along the same ancestor path in O(1)
        # per gather entry. Freed-turn pricing must compare plans by that main pool, not by
        # whichever incidental upstream conduit happens to be deepest in the chain.
        path_primary_source_prefix: dict[int, tuple[int | None, float]] = {}
        # Border -> ... -> node tuple for the authoritative parent pop, stored once so
        # every tile entry in the island can reuse it instead of walking/reversing the chain.
        path_nodes_prefix: dict[int, tuple[IslandFlowNode, ...]] = {}
        while bfs_queue:
            _, depth, _, _, num_friendly_1s_traversed, node_bfs, parent_node_bfs = heapq.heappop(bfs_queue)
            iid = node_bfs.island.unique_id
            if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                logbook.warning(
                    f"FE_DIAG_ORDER_GATHER_BFS_POP "
                    f"bp={border_pair.friendly_island_id}->{border_pair.target_island_id} "
                    f"candidate={self._diag_island_summary(node_bfs.island)} depth={depth} "
                    f"specialPenalty={num_friendly_1s_traversed} "
                    f"priority={_get_gather_queue_priority(node_bfs, depth):.4f} "
                    f"queued={[n.island.unique_id for _, _, _, _, _, n, _ in bfs_queue]} visited={sorted(bfs_visited)}"
                )
            if iid in bfs_visited:
                continue

            if (OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair)) and self.island_builder is not None:
                flow_from_ids = {edge.source_flow_node.island.unique_id for edge in node_bfs.flow_from}
                adjacent_friendlies: dict[int, list[tuple[int, int]]] = {}
                adjacent_block_diagnostics: list[tuple[int, list[tuple[int, int]], bool, bool]] = []
                for tile in node_bfs.island.tile_set:
                    for adj in tile.movable:
                        adj_island = self.island_builder.tile_island_lookup.raw[adj.tile_index]
                        if adj_island is None or adj_island.unique_id == node_bfs.island.unique_id:
                            continue
                        if adj_island.team != self.team:
                            continue
                        adjacent_friendlies.setdefault(adj_island.unique_id, []).append((adj.x, adj.y))
                        current_to_adj_blocked = self._is_blocked_by_threat_blocking_tiles(node_bfs.island, adj_island)
                        adj_to_current_blocked = self._is_blocked_by_threat_blocking_tiles(adj_island, node_bfs.island)
                        adjacent_block_diagnostics.append((adj_island.unique_id, [(adj.x, adj.y)], current_to_adj_blocked, adj_to_current_blocked))
                if adjacent_friendlies and (OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair)):
                    logbook.warning(
                        f"FE_DIAG_GATHER_ADJ_FLOW_FROM "
                        f"bp={border_pair.friendly_island_id}->{border_pair.target_island_id} "
                        f"candidate={self._diag_island_summary(node_bfs.island)} "
                        f"flowFrom={sorted(flow_from_ids)} "
                        f"adjFriendlies={[(iid2, sorted(coords), iid2 in flow_from_ids) for iid2, coords in sorted(adjacent_friendlies.items())]} "
                        f"threatBlocks={adjacent_block_diagnostics}"
                    )

            if depth > max_turns:
                if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                    logbook.warning(
                        f"FE_DIAG_ORDER_GATHER_BFS_SKIP_DEPTH "
                        f"bp={border_pair.friendly_island_id}->{border_pair.target_island_id} "
                        f"candidate={self._diag_island_summary(node_bfs.island)} depth={depth} maxTurns={max_turns}"
                    )
                continue

            bfs_visited.add(iid)
            if parent_node_bfs is not None:
                bfs_parent[iid] = parent_node_bfs

            contrib = friendlyContributionsByIslandId.get(node_bfs.island.unique_id, None)
            if contrib is None:
                raise ValueError(f"Contribution not found for island {node_bfs.island.unique_id}")

            node = contrib.flow_node
            island = node.island

            # Path-scoped gather accounting.
            # Tests/test_Expansion.py::test_should_gather_general_into_column_pocket_at_turn_94
            # The old global serial `current_turn` clock charged a turn slot for every tile of
            # every island the BFS popped, including zero-contribution islands on sibling
            # branches of the gather tree. That delayed a contributor's entry turn well past
            # its real march distance (the 11-army general was charged turn 6 when marching it
            # to the border takes 4), pushing the gather+capture plan over the remaining-round
            # turn budget so a 1-econ external won the knapsack instead.
            # `depth` already equals the cumulative tile_count along this node's BFS parent
            # chain (including this island), so this island's first tile sits at path position
            # depth - tile_count + 1, and each gather entry is keyed to that position. An
            # entry therefore represents the minimum serial schedule delivering this tile's
            # contribution to the border along a single path, instead of "every island popped
            # so far, serialized". Sibling-branch contributors that require their own separate
            # moves are intentionally not merged into the same entry (understating gathered
            # army is safe; overstating it produces infeasible plans).
            if parent_node_bfs is None:
                ancestor_contrib_sum = 0
                ancestor_primary_source_island_id = None
                ancestor_primary_source_spent = 0.0
            else:
                ancestor_contrib_sum = path_contrib_prefix[parent_node_bfs.island.unique_id]
                ancestor_primary_source_island_id, ancestor_primary_source_spent = (
                    path_primary_source_prefix[parent_node_bfs.island.unique_id])

            # Ancestor chain for this node's entries (border -> ... -> this node). Gather plans
            # should only contain the islands the delivering army actually traverses.
            if parent_node_bfs is None:
                included_friendly_path_nodes = (node_bfs,)
            else:
                included_friendly_path_nodes = path_nodes_prefix[parent_node_bfs.island.unique_id] + (node_bfs,)
            path_nodes_prefix[iid] = included_friendly_path_nodes

            # Full path contribution through every tile of this island, recorded for
            # descendants' ancestor sums regardless of where this island's own entries
            # get cut off by max_turns.
            gather_tile_contributions = self._get_friendly_island_gather_tile_contributions_reversed(island)
            island_total_contrib = 0
            for _, tile_contribution_total in gather_tile_contributions:
                island_total_contrib += tile_contribution_total
            path_contrib_prefix[iid] = ancestor_contrib_sum + island_total_contrib
            if island_total_contrib > ancestor_primary_source_spent:
                path_primary_source_prefix[iid] = (iid, float(island_total_contrib))
            else:
                path_primary_source_prefix[iid] = (
                    ancestor_primary_source_island_id, ancestor_primary_source_spent)

            path_running_contrib = ancestor_contrib_sum
            island_running_contrib = 0
            primary_army_source_island_id = ancestor_primary_source_island_id
            primary_army_source_spent = ancestor_primary_source_spent
            island_start_turn = depth - island.tile_count + 1

            # Process each tile individually (like capture lookup)
            i = 0
            for tile, tile_contribution in gather_tile_contributions:
                entry_turn = island_start_turn + i
                if entry_turn > max_turns:
                    break
                i += 1

                # Net army from this tile: tile.army (full army from tile)
                # minus traversal_cost applied only to the first tile of the island.
                # This matches the original logic: island.sum_army - traversal_cost
                # For multi-tile islands, each tile contributes its full army; the "leave 1 behind"
                # is implicit in the army movement mechanics, not subtracted here.

                # if tile.isCity or tile.isGeneral:
                #     tile_contribution = max(0, tile_contribution - num_friendly_1s_traversed)

                path_running_contrib += tile_contribution
                island_running_contrib += tile_contribution
                if island_running_contrib > primary_army_source_spent:
                    primary_army_source_island_id = iid
                    primary_army_source_spent = float(island_running_contrib)

                # We don't need a lookup entry for bad gathers. It cant be more useful than the shorter one, so skip for this level.
                if tile_contribution <= 0:
                    continue

                if not node.island.tiles_by_army[0].player == as_player:
                    if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                        logbook.warning(
                            f"GATHERS_SKIP_NO_OWNED_ROOT: {border_pair.friendly_island_id}->{border_pair.target_island_id} "
                            f"(cur {island.unique_id}) turn={entry_turn} tile={tile} "
                            f"includedFriends={[self._diag_island_anchor(n.island) for n in included_friendly_path_nodes]}"
                        )
                    continue

                # Multiple ancestor paths can place entries on the same turn; keep whichever
                # delivers more army by that deadline.
                existing_entry = lookup[entry_turn]
                if existing_entry is not None and existing_entry.gathered_army >= path_running_contrib:
                    continue

                # if tile_contribution >= 0:
                # Create entry for this exact turn count
                lookup[entry_turn] = FlowTurnsEntry(
                    turns=entry_turn,
                    required_army=0,
                    econ_value=0.0,
                    army_remaining=0,
                    gathered_army=path_running_contrib,
                    included_friendly_flow_nodes=included_friendly_path_nodes,
                    included_target_flow_nodes=tuple(),
                    incomplete_friendly_island_id=island.unique_id if island.tile_count > i else None,
                    incomplete_friendly_tile_count=island.tile_count - i,
                    incomplete_target_island_id=None,
                    incomplete_target_tile_count=0,
                    primary_army_source_island_id=primary_army_source_island_id,
                    primary_army_source_spent=primary_army_source_spent
                )
                if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                    logbook.info(
                        f"GATHERS: {border_pair.friendly_island_id}->{border_pair.target_island_id}  (cur {island.unique_id}) - Adding gather entry @{tile} for turn {entry_turn} with gathered army {int(path_running_contrib)}, "
                        f"tile contribution {tile_contribution:.2f}, incomplete {lookup[entry_turn].incomplete_friendly_tile_count}")

            next_num_friendly_1s_traversed = (
                num_friendly_1s_traversed
                + self._get_friendly_island_low_army_tile_count(node_bfs.island)
            )

            # Collect upstream gather sources from two channels, deduped:
            #   1. flow_from edges — the army MinCostFlow actually routed toward this island.
            #   2. physical friendly adjacency (border_islands) restricted to islands the upstream
            #      stream already selected (friendlyContributionsByIslandId), and ONLY when this node
            #      received no usable routed flow of its own (no friendly flow_from source). Side-feeding
            #      friendly chains that feed a captured neutral corridor (e.g. (3,2)-(3,1)-(3,0)) are
            #      spatially gatherable but were not routed by MinCostFlow, so they have no flow_from
            #      edge. Without this channel their army never reaches the gather lookup and the
            #      corridor plan is starved of the army needed to push through the neutrals into the
            #      enemy. Restricting to nodes without usable routed friendly inflow keeps normal
            #      flow-routed gathering (and its plan values) unchanged.
            #      border_islands is strictly tile-adjacent (TileIslandBuilder.debug_verify_all_islands).
            # UnitTests/test_FlowExpansion_*.py::test_builds_flow_plan_gathering_through_neutral_border_crossings
            # Tests/test_Expansion.py::test_should_expand_into_enemy_land_down_attack_line_not_east_neutrals
            # "No usable routed inflow" covers NON-EMPTY-but-non-friendly flow_from too: the solver
            # can push demand-saturation supply through a NEUTRAL transit island back into friendly
            # land (live u3LANpceP t73 routed 366@(9,6) -> 604@(8,6) -> 592@(7,6)), which dead-ended
            # the gather walk on a node that cannot deliver army while physically adjacent friendly
            # islands went unused. 'Usable' mirrors the gather filter below: same team and containing
            # at least one tile owned by as_player.
            gather_source_nodes: list[IslandFlowNode] = [edge.source_flow_node for edge in node_bfs.flow_from]
            has_usable_routed_friendly = any(
                edge.source_flow_node.island.team == self.team
                and self._friendly_island_has_player_tile(edge.source_flow_node.island, as_player)
                for edge in node_bfs.flow_from
            )
            if not has_usable_routed_friendly:
                seen_gather_source_ids: set[int] = {src.island.unique_id for src in gather_source_nodes}
                for neighbor_island in node_bfs.island.border_islands:
                    if neighbor_island.unique_id in seen_gather_source_ids:
                        continue
                    if neighbor_island.unique_id not in friendlyContributionsByIslandId:
                        continue
                    # The routed channel inherits the solver's threat-edge exclusions;
                    # physical neighbours need the same check applied explicitly.
                    if self._is_blocked_by_threat_blocking_tiles(neighbor_island, node_bfs.island):
                        continue
                    seen_gather_source_ids.add(neighbor_island.unique_id)
                    gather_source_nodes.append(friendlyContributionsByIslandId[neighbor_island.unique_id].flow_node)

            for src in gather_source_nodes:
                # Islands made entirely of other players' tiles (e.g. a teammate's general
                # sitting in a corridor) cannot deliver army and cannot be traversed by a
                # gather: moving our army onto their tile merges it into their ownership
                # permanently. Never route a gather through them.
                if (src.island.team == self.team
                        and src.island.unique_id not in bfs_visited
                        and self._friendly_island_has_player_tile(src.island, as_player)):
                    next_depth = depth + src.island.tile_count
                    bfs_sequence += 1
                    heapq.heappush(
                        bfs_queue,
                        (-_get_gather_queue_priority(src, next_depth), next_depth, src.island.unique_id, bfs_sequence, next_num_friendly_1s_traversed, src, node_bfs)
                    )
                    if OUTPUT_KNAPSACK_TEST_REPRO_LOGS or self._is_diag_border_pair(border_pair):
                        logbook.warning(
                            f"FE_DIAG_ORDER_GATHER_BFS_ENQUEUE "
                            f"bp={border_pair.friendly_island_id}->{border_pair.target_island_id} "
                            f"from={node_bfs.island.unique_id} src={self._diag_island_summary(src.island)} "
                            f"depth={next_depth} specialPenalty={next_num_friendly_1s_traversed} "
                            f"priority={_get_gather_queue_priority(src, next_depth):.4f}"
                        )

        return lookup

    def _build_prefix_table(
        self,
        lookup: list[FlowTurnsEntry | None]
    ) -> list[FlowTurnsEntry | None]:
        """Build prefix table with best entry up to each turn"""
        prefix = [None] * len(lookup)
        best_so_far = None

        for i in range(len(lookup)):
            entry = lookup[i]
            if entry is not None:
                # For capture tables, prefer higher econ_value
                # For gather tables, prefer higher gathered_army
                if best_so_far is None:
                    best_so_far = entry
                else:
                    # Simple comparison - could be made more sophisticated
                    if entry.econ_value > best_so_far.econ_value or entry.gathered_army > best_so_far.gathered_army:
                        best_so_far = entry

            prefix[i] = best_so_far

        return prefix

    def _calculate_max_flow_across_border(
        self,
        border_pair: FlowBorderPairKey,
        flow_graph: IslandMaxFlowGraph
    ) -> int:
        """Calculate the maximum flow capacity across this border pair"""
        # Find the flow nodes for this border pair
        friendly_node = None
        target_node = None

        for flow_lookup in [
            flow_graph.flow_node_lookup_by_island_no_neut,
            flow_graph.flow_node_lookup_by_island_inc_neut if self._allow_neut_only_flow else None,
        ]:
            if flow_lookup is None:
                continue
            if (border_pair.friendly_island_id in flow_lookup and
                border_pair.target_island_id in flow_lookup):
                friendly_node = flow_lookup[border_pair.friendly_island_id]
                target_node = flow_lookup[border_pair.target_island_id]
                break

        if friendly_node is None or target_node is None:
            return 0

        # Sum the capacity of edges between these nodes
        max_flow = 0
        for edge in friendly_node.flow_to:
            if edge.target_flow_node.island.unique_id == border_pair.target_island_id:
                max_flow += edge.edge_army

        return max_flow

    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__enemy_city_capture_should_create_distinct_enriched_entries_per_gather_support
    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__enemy_city_capture_value_should_increase_with_extra_post_capture_gather
    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__multiple_enemy_city_captures_should_gain_value_from_additional_gather
    # UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests::test_should_find_delayed_enemy_city_capture_when_support_is_exactly_enough_after_city_growth
    # UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests::test_should_capture_bC3_and_b1_but_not_bC1_with_delayed_multi_city_support
    # UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests::test_should_capture_bC1_as_well_when_delayed_multi_city_support_is_high_enough
    # UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests::test_should_capture_b1_after_bC1_when_delayed_multi_city_support_is_extremely_high
    # FlowExpansion city valuation must match the ArmyInterceptor-style contest-city scaling: each captured enemy city gets a flat +6 econ bonus, and any extra army that keeps flowing after the capture is converted into additional city value using max(0.2, enemy_city_count - 2) as the divisor so one captured city does not immediately outpace the remaining city growth clock.
    # FlowExpansion Phase 3 must preserve multiple gather-supported variants of the same capture plan because additional gathered army after a city capture increases the army that can continue from those captured enemy cities.
    def _calculate_enemy_city_bonus_for_capture_entry(
        self,
        gather_entry: FlowTurnsEntry,
        enemy_city_count: int,
        active_city_count: int,
        city_army_requirements: tuple[int, ...],
    ) -> float:
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
        # the caller precomputes the active-city turns and per-city required
        # armies once per capture entry; this bonus only does arithmetic now
        # instead of rescanning the capture entry's target flow nodes for every
        # supporting gather variant.
        if enemy_city_count <= 0 or active_city_count <= 0:
            return 0.0

        effective_army = gather_entry.gathered_army - active_city_count * (gather_entry.turns // 2)
        city_armies_reached = [effective_army - army for army in city_army_requirements if effective_army > army]
        flat_city_capture_bonus = 6.0 * active_city_count
        if not city_armies_reached:
            return flat_city_capture_bonus

        average_army_reaching_city = sum(city_armies_reached) / len(city_armies_reached)
        return flat_city_capture_bonus # + average_army_reaching_city // max(0.5, enemy_city_count - 2)
        # ^ idk what the fuck i was thinking with this but it seems pretty dogshit to try to include here UNLESS we take into account their defensive fog army... Which would need to be passed in to determine how many moves we can hold here.
        # realistically we already have other places responsible for city contestation so i really dont understand why we'd do this here at all,
        # especially when those places already properly take into account their ability to defend and predict how many turns we can expect to hold semi-accurately etc.

    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__enemy_city_capture_should_create_distinct_enriched_entries_per_gather_support
    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__enemy_city_capture_value_should_increase_with_extra_post_capture_gather
    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__multiple_enemy_city_captures_should_gain_value_from_additional_gather
    # The lookup generator must retain every gather entry that can fund a capture entry so FlowExpansion can value enemy-city recaptures using the exact amount of army that remains available after each city is taken.
    def _find_all_gather_support_entries(
        self,
        capture_entry: FlowTurnsEntry,
        gather_entries: list[FlowTurnsEntry | None],
        active_city_count: int | None = None,
    ) -> list[FlowTurnsEntry]:
        required_army = capture_entry.required_army
        if active_city_count is None:
            active_city_count = sum(1 for _ in self._iter_active_enemy_city_turns(capture_entry))
        supporting_entries: list[FlowTurnsEntry] = []

        for gather_entry in gather_entries:
            if gather_entry is None:
                continue
            effective_gathered_army = self._get_effective_gathered_army_for_capture_entry(
                capture_entry, gather_entry, active_city_count)
            if effective_gathered_army < required_army:
                continue
            supporting_entries.append(gather_entry)

        return supporting_entries

    def _capture_entry_includes_enemy_city(
        self,
        capture_entry: FlowTurnsEntry,
    ) -> bool:
        for node in capture_entry.included_target_flow_nodes:
            island = node.island
            if island.team != self.target_team:
                continue
            for tile in island.tile_set:
                if tile.isCity:
                    return True
        return False

    # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
    # single shared traversal of a capture entry's active enemy-city turns.
    # Phase 3 used to rescan these target-node tiles once per gather candidate
    # (the count lived inside the effective-army helper), which multiplied the
    # per-capture-entry scan by the gather-entry count on large lookup tables.
    def _iter_active_enemy_city_turns(self, capture_entry: FlowTurnsEntry) -> typing.Iterator[int]:
        capture_turn = 0
        for node in capture_entry.included_target_flow_nodes:
            for tile in node.island.tiles_by_army:
                capture_turn += 1
                if capture_turn > capture_entry.turns:
                    return
                if node.island.team == self.target_team and tile.isCity:
                    yield capture_turn

    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__enemy_city_growth_should_block_delayed_gather_capture_when_support_arrives_too_late
    # UnitTests/FlowExpansionSubtests/test_FlowExpansion_LookupGeneration.py::FlowExpansionLookupGenerationTests::test_lookup_generation__enemy_city_growth_should_still_allow_delayed_capture_when_support_is_exactly_enough
    # Enemy cities keep growing while extra gather turns are spent before the capture is executed, so the usable gathered army must be reduced by 1 per active city for every 2 gather turns.
    def _get_effective_gathered_army_for_capture_entry(
        self,
        capture_entry: FlowTurnsEntry,
        gather_entry: FlowTurnsEntry,
        active_city_count: int | None = None,
    ) -> int:
        if active_city_count is None:
            active_city_count = sum(1 for _ in self._iter_active_enemy_city_turns(capture_entry))
        delayed_city_growth_penalty = active_city_count * (gather_entry.turns // 2)
        return gather_entry.gathered_army - delayed_city_growth_penalty

    def _get_capture_entry_first_core_step(self, capture_entry: FlowTurnsEntry) -> int | None:
        """First 1-based capture turn whose tile enters the enemy-side core play area."""
        if not self.enemy_core_play_area:
            return None
        core_area = self.enemy_core_play_area
        offset_cache = self._island_first_core_offset
        base = 0
        for node in capture_entry.included_target_flow_nodes:
            island = node.island
            offset = offset_cache.get(island.unique_id, -1)
            if offset < 0:
                offset = 0
                for tile_offset, tile in enumerate(island.tiles_by_army, start=1):
                    if tile in core_area:
                        offset = tile_offset
                        break
                offset_cache[island.unique_id] = offset
            if offset > 0 and base + offset <= capture_entry.turns:
                return base + offset
            base += island.tile_count
            if base >= capture_entry.turns:
                break
        return None

    def _calculate_friendly_gather_regen_credit(self, gather_entry: FlowTurnsEntry) -> int:
        """Credit friendly city/general regen (+1 army every 2 turns before departure)
        over the gather entry's turns."""
        total_turns = gather_entry.turns
        if total_turns < 2:
            return 0
        regen = 0
        dist_from_border = 0
        for node in gather_entry.included_friendly_flow_nodes:
            island = node.island
            if gather_entry.incomplete_friendly_island_id == island.unique_id:
                used = island.tile_count - gather_entry.incomplete_friendly_tile_count
                tiles = island.tiles_by_army[island.tile_count - used:]
            else:
                tiles = island.tiles_by_army
            for tile in tiles:
                if (tile.isCity or tile.isGeneral) and self.map.is_tile_friendly(tile):
                    depart_turn = max(0, total_turns - dist_from_border)
                    regen += depart_turn // 2
                dist_from_border += 1
        return regen

    def _get_flow_entry_core_sink_metadata(
            self,
            capture_entry: FlowTurnsEntry,
            gather_entry: FlowTurnsEntry,
            first_core_step: int | None,
            active_city_count: int,
    ) -> tuple[bool, int, int]:
        """(attacks_enemy_core, core_surplus_army, core_meeting_turn) for a flow entry."""
        if first_core_step is None or self.enemy_core_sink is None:
            return (False, 0, 0)
        effective_gathered = self._get_effective_gathered_army_for_capture_entry(capture_entry, gather_entry, active_city_count)
        regen_credit = self._calculate_friendly_gather_regen_credit(gather_entry)
        surplus = max(0, effective_gathered + regen_credit - capture_entry.required_army)
        meeting_turn = snap_to_core_meeting_turn(self.map.cycleTurn, gather_entry.turns + first_core_step)
        if meeting_turn is None:
            # arrives in the end-of-round sprint: exempt from the mid-round fog sink
            return (False, 0, 0)
        return (True, surplus, meeting_turn)

    def _get_external_option_core_sink_metadata(self, ext_opt: ExternalPlanOption) -> tuple[bool, int, int]:
        """(attacks_enemy_core, core_surplus_army, core_meeting_turn) for an external option."""
        if not self.enemy_core_play_area or self.enemy_core_sink is None:
            return (False, 0, 0)
        plan = ext_opt.plan
        core_area = self.enemy_core_play_area

        def is_hostile_core(tile: Tile) -> bool:
            return tile in core_area and not self.map.is_tile_friendly(tile)

        if isinstance(plan, FogInterceptLaunchOption):
            # The fog contact bid already prices the fight and its survivors.
            return (False, 0, 0)

        if isinstance(plan, LaunchPlanOption):
            delay = max(0, plan.launch_turn - self.map.turn)
            first_core_step = None
            regen_credit = delay // 2  # the general itself regens over the launch delay
            tile_list = plan.path.tileList
            for step, tile in enumerate(tile_list[1:], start=1):
                if tile.isCity and self.map.is_tile_friendly(tile):
                    regen_credit += (delay + step) // 2
                if first_core_step is None and is_hostile_core(tile):
                    first_core_step = step
            if first_core_step is None and plan.followup_captures > 0 and plan.path.tail is not None:
                tail = plan.path.tail.tile
                if tail in core_area and not self.map.is_tile_friendly(tail):
                    first_core_step = plan.path.length + 1
                elif any(is_hostile_core(adj) for adj in tail.movable):
                    first_core_step = plan.path.length + 1
            if first_core_step is None:
                return (False, 0, 0)
            surplus = max(0, int(plan.path.value) + regen_credit - 2 * plan.followup_captures)
            meeting_turn = snap_to_core_meeting_turn(self.map.cycleTurn, delay + first_core_step)
            if meeting_turn is None:
                return (False, 0, 0)
            return (True, surplus, meeting_turn)

        # Other external plans (ReinjectedPlanOption, Path, GatherCapturePlan, etc.):
        # simulate virtual army over the move list exactly like
        # ExpansionPlanPersistence.advance_and_revalue_options.
        moves = [m for m in plan.get_move_list() if m is not None]
        virtual_army: dict[int, int] = {}
        virtual_owned: set[int] = set()
        growth_last: dict[int, int] = {}
        first_core_step = None
        core_column_tiles: set[int] = set()
        for step, move in enumerate(moves, start=1):
            src = move.source
            dst = move.dest
            step_turn = self.map.turn + step
            for tile in (src, dst):
                ti = tile.tile_index
                last = growth_last.get(ti, self.map.turn)
                owner = self.map.player_index if ti in virtual_owned else tile.player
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
            if src.player != self.map.player_index and src.tile_index not in virtual_owned:
                break
            src_army = virtual_army.get(src.tile_index, src.army)
            movable = src_army // 2 if move.move_half else src_army - 1
            if movable <= 0:
                break
            src_residual = src_army - movable
            dst_army = virtual_army.get(dst.tile_index, dst.army)
            if self.map.is_tile_friendly(dst) or dst.tile_index in virtual_owned:
                virtual_army[src.tile_index] = src_residual
                virtual_army[dst.tile_index] = dst_army + movable
                if src.tile_index in core_column_tiles:
                    core_column_tiles.add(dst.tile_index)
                continue
            if dst.isMountain or dst.isGeneral or movable <= dst_army:
                break
            capture_leftover = movable - dst_army
            virtual_army[src.tile_index] = src_residual
            virtual_army[dst.tile_index] = capture_leftover
            virtual_owned.add(dst.tile_index)
            if is_hostile_core(dst):
                if first_core_step is None:
                    first_core_step = step
                core_column_tiles.add(dst.tile_index)
            elif src.tile_index in core_column_tiles:
                core_column_tiles.add(dst.tile_index)

        rough_core_army_penalty = 0
        covered_tiles = set()
        for move in moves:
            covered_tiles.add(move.source)
            covered_tiles.add(move.dest)
        rough_first_core = False
        for tile in ext_opt.tile_set:
            if tile in covered_tiles or self.map.is_tile_friendly(tile) or tile not in core_area:
                continue
            rough_first_core = True
            rough_core_army_penalty += tile.army + 1
        if first_core_step is None:
            if not rough_first_core:
                return (False, 0, 0)
            first_core_step = len(moves) + 1
        # Don't reuse army already spent on the listed captures, or leftovers
        # from unrelated branches that never entered core.
        surviving_army = sum(max(0, virtual_army[i] - 1) for i in core_column_tiles) - rough_core_army_penalty
        meeting_turn = snap_to_core_meeting_turn(self.map.cycleTurn, first_core_step)
        if meeting_turn is None:
            return (False, 0, 0)
        return (True, max(0, surviving_army), meeting_turn)

    def _set_core_followup_metadata(self, option: GenericTilePlanOption) -> None:
        """Describe cheap one-hop enemy captures beyond a core option's priced footprint."""
        item = option.item
        if isinstance(item, ExternalPlanOption):
            plan = item.plan
            if isinstance(plan, LaunchPlanOption) and plan.followup_captures > 0:
                # A projected launch suffix already spends moves and army on
                # extra captures, but has no known endpoint to extend.
                option.core_unlocated_captures = plan.followup_captures
                return
            last_move = next((move for move in reversed(plan.get_move_list()) if move is not None), None)
            if last_move is None or self.map.is_tile_on_team(last_move.dest, self.team):
                return
            exits: typing.Iterable[Tile] = (last_move.dest,)
        else:
            capture = item.capture_entry
            if not capture.included_target_flow_nodes:
                return
            tail = capture.included_target_flow_nodes[-1].island
            if tail.team == self.team or tail.unique_id == capture.incomplete_target_island_id:
                return  # The exact exit from a partial island is not known before materialization.
            exits = tail.tile_set
        option.core_followup_tiles = frozenset(
            tile for exit_tile in exits for tile in exit_tile.movable
            if tile not in option.tileSet and self.map.is_tile_on_team(tile, self.target_team)
            and tile.army <= 2 and not (tile.isObstacle or tile.isCity or tile.isGeneral or tile.isSwamp or tile.isDesert)
            and not self._is_hard_negative_tile(tile))

    # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_threat_adjacent_to_vacated_tile:
    # Prices a flow entry's enemy-recapture exposure for the grouped knapsack.
    # The tile set is reconstructed the same way the capture/gather lookup
    # tables ordered it - capture islands contribute their army-ordered prefix
    # (tiles_by_army order is the stream's capture order) and gather islands
    # their low-army tail (gather entries consume reversed(tiles_by_army)).
    # The plan-final tile is the deepest capture of the last target island and
    # its remaining army is effective_gathered - required + 1: required_army
    # counts a +1 win-by-1 margin on the final capture that stays on the tile
    # rather than being spent.
    def _get_flow_entry_recapture_penalty(
            self,
            enriched: EnrichedFlowTurnsEntry,
            enemy_neighbors_by_tile: dict[Tile, tuple[Tile, ...]] | None = None,
    ) -> float:
        gather_entry = enriched.gather_entry
        capture_entry = enriched.capture_entry
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
        # an empty precomputed enemy-neighbor map means no plan tile can ever be
        # threatened, so skip the whole plan-tile/enemy-city scan.
        if enemy_neighbors_by_tile is not None and not enemy_neighbors_by_tile:
            return 0.0
        plan_tiles: set[Tile] = set()
        for node in gather_entry.included_friendly_flow_nodes:
            island = node.island
            if gather_entry.incomplete_friendly_island_id == island.unique_id:
                used = island.tile_count - gather_entry.incomplete_friendly_tile_count
                plan_tiles.update(island.tiles_by_army[island.tile_count - used:])
            else:
                plan_tiles.update(island.tile_set)
        for node in capture_entry.included_target_flow_nodes:
            island = node.island
            if capture_entry.incomplete_target_island_id == island.unique_id:
                used = island.tile_count - capture_entry.incomplete_target_tile_count
                plan_tiles.update(island.tiles_by_army[:used])
            else:
                plan_tiles.update(island.tile_set)
        final_tile: Tile | None = None
        if len(capture_entry.included_target_flow_nodes) > 0:
            last_island = capture_entry.included_target_flow_nodes[-1].island
            if capture_entry.incomplete_target_island_id == last_island.unique_id:
                used = last_island.tile_count - capture_entry.incomplete_target_tile_count
                if used > 0:
                    final_tile = last_island.tiles_by_army[used - 1]
            elif last_island.tile_count > 0:
                final_tile = last_island.tiles_by_army[-1]
        remaining = 0
        # The final tile's leftover army only matters when an enemy stack outside
        # the plan actually borders it; otherwise no recapture branch can ever
        # reach it, so skip the effective-gathered scan entirely.
        if final_tile is not None and (enemy_neighbors_by_tile is None
                or any(adj not in plan_tiles for adj in enemy_neighbors_by_tile.get(final_tile, ()))):
            effective_gathered = self._get_effective_gathered_army_for_capture_entry(capture_entry, gather_entry)
            remaining = max(0, effective_gathered - capture_entry.required_army + 1)
        return ExpandUtils.get_enemy_recapture_penalty(
            self.map, plan_tiles, final_tile, remaining, self.map.player_index,
            enemyNeighborsByTile=enemy_neighbors_by_tile)

    def _find_minimum_gather_support(
        self,
        capture_entry: FlowTurnsEntry,
        gather_entries: list[FlowTurnsEntry | None],
        active_city_count: int | None = None,
    ) -> FlowTurnsEntry | None:
        required_army = capture_entry.required_army
        if required_army <= 0:
            return gather_entries[0]

        if active_city_count is None:
            active_city_count = sum(1 for _ in self._iter_active_enemy_city_turns(capture_entry))

        # Array order is already earliest-turn-first, so the first sufficient
        # gather entry is the minimum support; the old best_turn bookkeeping
        # could never be beaten by a later (higher-index) entry anyway.
        for gather_entry in gather_entries:
            if gather_entry is None:
                continue
            effective_gathered_army = self._get_effective_gathered_army_for_capture_entry(
                capture_entry, gather_entry, active_city_count)
            if effective_gathered_army < required_army:
                continue
            return gather_entry

        return None

    def _capture_entry_attacks_expected_enemy_path(
        self,
        capture_entry: FlowTurnsEntry,
    ) -> bool:
        if self.enemy_attack_path_tiles is None:
            return False

        capture_turn = 0
        for node in capture_entry.included_target_flow_nodes:
            for tile in node.island.tiles_by_army:
                capture_turn += 1
                if capture_turn > capture_entry.turns:
                    return False
                if tile in self.enemy_attack_path_tiles:
                    return True
        return False

    def _find_enemy_path_gather_support_entries(
        self,
        capture_entry: FlowTurnsEntry,
        gather_entries: list[FlowTurnsEntry | None],
        minimum_gather_support: FlowTurnsEntry | None,
        active_city_count: int,
    ) -> list[FlowTurnsEntry]:
        if minimum_gather_support is None:
            return []

        max_gather_turns = len(gather_entries) - 1 - capture_entry.turns
        if max_gather_turns <= minimum_gather_support.turns:
            return [minimum_gather_support]

        # The minimum support's effective army is loop-invariant; computing it
        # once keeps the per-candidate scan to a single effective-army eval.
        minimum_effective_gathered_army = self._get_effective_gathered_army_for_capture_entry(
            capture_entry,
            minimum_gather_support,
            active_city_count,
        )

        candidates: list[tuple[float, int, FlowTurnsEntry]] = []
        for gather_entry in gather_entries:
            if gather_entry is None:
                continue
            if gather_entry.turns <= minimum_gather_support.turns or gather_entry.turns > max_gather_turns:
                continue

            effective_gathered_army = self._get_effective_gathered_army_for_capture_entry(
                capture_entry, gather_entry, active_city_count)
            if effective_gathered_army < capture_entry.required_army:
                continue

            extra_turns = gather_entry.turns - minimum_gather_support.turns
            marginal_army = effective_gathered_army - minimum_effective_gathered_army
            if marginal_army < 8:
                continue

            candidates.append((marginal_army / extra_turns, marginal_army, gather_entry))

        candidates.sort(key=lambda c: (c[0], c[1], -c[2].turns), reverse=True)
        support_entries = [minimum_gather_support]
        for _, _, gather_entry in candidates[:2]:
            support_entries.append(gather_entry)
        return support_entries

    def _find_enemy_core_gather_support_entries(
        self,
        capture_entry: FlowTurnsEntry,
        gather_entries: list[FlowTurnsEntry | None],
        minimum_gather_support: FlowTurnsEntry | None,
        active_city_count: int,
        first_core_step: int,
        turn_budget: int | None,
        gather_regen_credits: dict[int, int] | None = None,
        max_gather_army_plus_regen: int = 0,
    ) -> list[FlowTurnsEntry]:
        """Gather tiers preserved for a core-attacking capture entry: the minimum support,
        the earliest entry solo-satisfying each meeting bucket's sink, and up to three
        high-army tiers so multi-border pushes can combine to satisfy the sink.

        Single linear pass: gather entries are indexed by ascending turns, so the first
        entry meeting a bucket's sink requirement is that bucket's earliest solo-satisfier,
        and the top marginal-army tiers are tracked inline without sorting."""
        if minimum_gather_support is None:
            return []
        sink = self.enemy_core_sink
        required_army = capture_entry.required_army
        # Even the deepest gather plus regen cannot field a positive surplus past the
        # capture requirement: no tier can solo-satisfy or meaningfully combine toward
        # any sink bucket, so skip the core-tier scan entirely.
        if max_gather_army_plus_regen > 0 and max_gather_army_plus_regen - required_army <= 0:
            return [minimum_gather_support]
        cycle_turn = self.map.cycleTurn
        min_turns = minimum_gather_support.turns
        capture_turns = capture_entry.turns
        sink_by_meeting_turn = sink.sink_by_meeting_turn
        if gather_regen_credits is None:
            gather_regen_credits = {}

        best_solo_by_bucket: dict[int, FlowTurnsEntry] = {}
        highest_army_entry: FlowTurnsEntry | None = None
        highest_army = -1
        highest_surplus = -1
        minimum_effective: int | None = None
        top2: list[tuple[tuple[float, int, int], FlowTurnsEntry]] = []

        for gather_entry in gather_entries:
            if gather_entry is None:
                continue
            if turn_budget is not None and gather_entry.turns + capture_turns > turn_budget:
                continue
            effective = self._get_effective_gathered_army_for_capture_entry(
                capture_entry, gather_entry, active_city_count)
            regen = gather_regen_credits.get(id(gather_entry))
            if regen is None:
                regen = self._calculate_friendly_gather_regen_credit(gather_entry)
            surplus = effective + regen - required_army
            if surplus > highest_surplus:
                highest_surplus = surplus
            snapped = snap_to_core_meeting_turn(cycle_turn, gather_entry.turns + first_core_step)
            if snapped is not None and snapped not in best_solo_by_bucket:
                req_sink = sink_by_meeting_turn.get(snapped, 0)
                if req_sink > 0 and surplus >= req_sink:
                    best_solo_by_bucket[snapped] = gather_entry
            if gather_entry.turns <= min_turns or effective < required_army:
                continue
            if effective > highest_army:
                highest_army = effective
                highest_army_entry = gather_entry
            if minimum_effective is None:
                minimum_effective = self._get_effective_gathered_army_for_capture_entry(
                    capture_entry, minimum_gather_support, active_city_count)
            extra_turns = gather_entry.turns - min_turns
            marginal_army = effective - minimum_effective
            if marginal_army <= 0 or extra_turns <= 0:
                continue
            key = (marginal_army / extra_turns, marginal_army, -gather_entry.turns)
            if len(top2) < 2:
                top2.append((key, gather_entry))
                top2.sort(key=lambda c: c[0], reverse=True)
            elif key > top2[-1][0]:
                top2[-1] = (key, gather_entry)
                top2.sort(key=lambda c: c[0], reverse=True)

        kept: list[FlowTurnsEntry] = [minimum_gather_support]
        kept_ids: set[int] = {id(minimum_gather_support)}
        for meeting_turn, req_sink in sorted(sink_by_meeting_turn.items()):
            if req_sink <= 0:
                continue
            best = best_solo_by_bucket.get(meeting_turn)
            if best is not None and id(best) not in kept_ids:
                kept.append(best)
                kept_ids.add(id(best))
        # No positive-surplus tier exists at all: deeper gathers cannot help meet any
        # sink or combine profitably, so keep only the minimum support.
        if highest_surplus <= 0:
            return kept
        for _, gather_entry in top2:
            if id(gather_entry) not in kept_ids:
                kept.append(gather_entry)
                kept_ids.add(id(gather_entry))
        if highest_army_entry is not None and id(highest_army_entry) not in kept_ids:
            kept.append(highest_army_entry)
            kept_ids.add(id(highest_army_entry))
        return kept

    def _calculate_enemy_path_over_gather_bonus(
        self,
        capture_entry: FlowTurnsEntry,
        supporting_gather_entry: FlowTurnsEntry,
        minimum_gather_support: FlowTurnsEntry | None,
        active_city_count: int,
        attacks_enemy_path: bool,
    ) -> float:
        if minimum_gather_support is None or supporting_gather_entry.turns <= minimum_gather_support.turns:
            return 0.0
        if not attacks_enemy_path:
            return 0.0

        effective_army = self._get_effective_gathered_army_for_capture_entry(
            capture_entry, supporting_gather_entry, active_city_count)
        minimum_effective_army = self._get_effective_gathered_army_for_capture_entry(
            capture_entry, minimum_gather_support, active_city_count)
        marginal_army = max(0, effective_army - minimum_effective_army)
        return min(4.0, marginal_army * 0.1)

    def _postprocess_flow_stream_gather_capture_lookup_pairs(
        self,
        lookup_tables: list[FlowArmyTurnsLookupTable],
        turn_budget: int | None = None,
    ) -> None:
        """
        Phase 3: Enrich capture entries with minimum gather support.

        For each border pair and each capture entry:
        - find the minimum-turn gather entry whose gathered_army >= capture.required_army
        - record:
          - gather_index
          - turns = capture.turns + gather.turns
          - combined_value_density = capture.econ_value / turns

        turn_budget, when given, drops gather+capture combinations that can
        never fit the round before their value bonuses are computed; direct
        unit-test callers that omit it still see the raw streams (the Phase 4
        weight gate rejects them there instead).
        """
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
        # the enemy team city count and each capture entry's active-city turns /
        # enemy-path flag are computed once per entry and threaded into the
        # gather-support helpers; previously every helper rescanned the same
        # target-node tiles per gather candidate (O(captures x gathers x tiles)).
        enemy_city_count = self.map.players[self.target_team].cityCount
        over_budget_count = 0
        core_sink_phase_active = self.enemy_core_sink is not None and bool(self.enemy_core_play_area)
        for lookup_table in lookup_tables:
            capture_entries = lookup_table.capture_entries_by_turn
            gather_entries = lookup_table.gather_entries_by_turn
            should_log_gather_support = SHOULD_LOG_BORDER_PAIR_GATHER_SUPPORT and self.log_debug
            gather_regen_credits: dict[int, int] | None = None
            max_gather_army_plus_regen = 0
            if core_sink_phase_active:
                gather_regen_credits = {
                    id(g): self._calculate_friendly_gather_regen_credit(g)
                    for g in gather_entries if g is not None
                }
                max_gather_army_plus_regen = max(
                    (g.gathered_army + gather_regen_credits.get(id(g), 0)
                     for g in gather_entries if g is not None),
                    default=0)

            # Create enriched capture entries list
            enriched_captures = []

            for capture_turn, capture_entry in enumerate(capture_entries):
                if capture_entry is None or capture_turn == 0:
                    continue

                active_city_turns = tuple(self._iter_active_enemy_city_turns(capture_entry))
                active_city_count = len(active_city_turns)
                attacks_enemy_path = self._capture_entry_attacks_expected_enemy_path(capture_entry)
                first_core_step = None
                if self.enemy_core_sink is not None and self.enemy_core_play_area:
                    first_core_step = self._get_capture_entry_first_core_step(capture_entry)

                minimum_gather_support = None
                if self._capture_entry_includes_enemy_city(capture_entry):
                    supporting_gather_entries = self._find_all_gather_support_entries(
                        capture_entry, gather_entries, active_city_count
                    )
                else:
                    minimum_gather_support = self._find_minimum_gather_support(
                        capture_entry, gather_entries, active_city_count
                    )
                    if first_core_step is not None:
                        supporting_gather_entries = self._find_enemy_core_gather_support_entries(
                            capture_entry,
                            gather_entries,
                            minimum_gather_support,
                            active_city_count,
                            first_core_step,
                            turn_budget,
                            gather_regen_credits,
                            max_gather_army_plus_regen,
                        )
                    elif attacks_enemy_path:
                        supporting_gather_entries = self._find_enemy_path_gather_support_entries(
                            capture_entry,
                            gather_entries,
                            minimum_gather_support,
                            active_city_count,
                        )
                    else:
                        supporting_gather_entries = [] if minimum_gather_support is None else [minimum_gather_support]

                if supporting_gather_entries:
                    city_army_requirements = tuple(
                        capture_entries[t].required_army
                        for t in active_city_turns
                        if capture_entries[t] is not None
                    )
                    for supporting_gather_entry in supporting_gather_entries:
                        turns = capture_entry.turns + supporting_gather_entry.turns
                        if turn_budget is not None and turns > turn_budget:
                            over_budget_count += 1
                            continue
                        capture_econ_value = capture_entry.econ_value + self._calculate_enemy_city_bonus_for_capture_entry(
                            supporting_gather_entry,
                            enemy_city_count,
                            active_city_count,
                            city_army_requirements,
                        )
                        # This attempts to convince FlowExpand to spend a few extra turns to gather the full attack army even if it didn't completely route through the collision army.
                        # TODO I highly doubt this is the correct way to do it, remove later? Investigate the code though, haven't read it.
                        enemy_path_over_gather_bonus = 0.0
                        if first_core_step is None:
                            # The core econ adjustment replaces the
                            # enemy-path over-gather bonus for core-attacking entries.
                            enemy_path_over_gather_bonus = self._calculate_enemy_path_over_gather_bonus(
                                capture_entry,
                                supporting_gather_entry,
                                minimum_gather_support,
                                active_city_count,
                                attacks_enemy_path,
                            )
                        capture_econ_value += enemy_path_over_gather_bonus
                        enriched_capture_entry = FlowTurnsEntry(
                            turns=capture_entry.turns,
                            required_army=capture_entry.required_army,
                            econ_value=capture_econ_value,
                            army_remaining=capture_entry.army_remaining,
                            gathered_army=capture_entry.gathered_army,
                            included_friendly_flow_nodes=capture_entry.included_friendly_flow_nodes,
                            included_target_flow_nodes=capture_entry.included_target_flow_nodes,
                            incomplete_friendly_island_id=capture_entry.incomplete_friendly_island_id,
                            incomplete_friendly_tile_count=capture_entry.incomplete_friendly_tile_count,
                            incomplete_target_island_id=capture_entry.incomplete_target_island_id,
                            incomplete_target_tile_count=capture_entry.incomplete_target_tile_count,
                            enemy_captures=capture_entry.enemy_captures,
                        )
                        combined_value_density = (capture_econ_value / turns
                                                if turns > 0 else 0.0)

                        attacks_core_meta = False
                        core_surplus_meta = 0
                        core_meeting_meta = 0
                        if first_core_step is not None and self.enemy_core_sink is not None:
                            meeting_meta = snap_to_core_meeting_turn(
                                self.map.cycleTurn, supporting_gather_entry.turns + first_core_step)
                            if meeting_meta is not None:
                                effective_meta = self._get_effective_gathered_army_for_capture_entry(
                                    capture_entry, supporting_gather_entry, active_city_count)
                                regen_meta = 0
                                if gather_regen_credits is not None:
                                    regen_meta = gather_regen_credits.get(id(supporting_gather_entry), 0)
                                else:
                                    regen_meta = self._calculate_friendly_gather_regen_credit(supporting_gather_entry)
                                attacks_core_meta = True
                                core_surplus_meta = max(0, effective_meta + regen_meta - capture_entry.required_army)
                                core_meeting_meta = meeting_meta
                        enriched_capture = EnrichedFlowTurnsEntry(
                            capture_entry=enriched_capture_entry,
                            gather_entry=supporting_gather_entry,
                            gather_index=supporting_gather_entry.turns,
                            turns=turns,
                            combined_value_density=combined_value_density,
                            attacks_enemy_core=attacks_core_meta,
                            core_surplus_army=core_surplus_meta,
                            core_meeting_turn=core_meeting_meta,
                        )

                        enriched_captures.append(enriched_capture)

                        if enemy_path_over_gather_bonus > 0.0 and self.log_debug:
                            logbook.info(
                                f"FE_ENEMY_PATH_OVERGATHER {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)} "
                                f"captureTurn={capture_turn} gatherTurn={supporting_gather_entry.turns} "
                                f"minGatherTurn={minimum_gather_support.turns if minimum_gather_support is not None else -1} "
                                f"gatheredArmy={supporting_gather_entry.gathered_army} "
                                f"minGatheredArmy={minimum_gather_support.gathered_army if minimum_gather_support is not None else -1} "
                                f"bonus={enemy_path_over_gather_bonus:.2f} totalEcon={capture_econ_value:.2f}"
                            )

                        if should_log_gather_support:
                            logbook.info(f"Border pair {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)}: "
                                         f"Capture turn {capture_turn} (army={capture_entry.required_army}) "
                                         f"paired with gather turn {supporting_gather_entry.turns} (army={supporting_gather_entry.gathered_army}) "
                                         f"-> total econ {capture_econ_value:.2f} / combined cost {turns} = density {combined_value_density:.3f}")
                else:
                    # No gather support available for this capture
                    if should_log_gather_support:
                        logbook.info(f"Border pair {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)}: "
                                     f"Capture turn {capture_turn} (army={capture_entry.required_army}) "
                                     f"has no sufficient gather support")
                    break

            # Store enriched captures in the lookup table
            lookup_table.enriched_capture_entries = enriched_captures
            if self.log_debug and self._is_diag_lookup_table(lookup_table):
                logbook.warning(
                    f"FE_DIAG_ENRICHED {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)}: "
                    f"{[self._diag_enriched_summary(e) for e in enriched_captures]}"
                )

        if over_budget_count:
            logbook.info(f'FE phase3 over-budget options: {over_budget_count}')

    def _is_diag_lookup_table(self, lookup_table: FlowArmyTurnsLookupTable) -> bool:
        return self._is_diag_border_pair(lookup_table.border_pair)

    def _diag_enriched_summary(self, entry: EnrichedFlowTurnsEntry) -> str:
        return (
            f"cost{entry.turns}:density{entry.combined_value_density:.3f}:"
            f"cap[{self._diag_entry_summary(entry.capture_entry)}]:"
            f"gath[{self._diag_entry_summary(entry.gather_entry)}]"
        )

    def _convert_additional_options_to_external(
        self,
        additional_options: typing.List[TilePlanInterface],
        turns: int,
        preserve_pricing_baselines: bool = False,
    ) -> list[ExternalPlanOption]:
        """
        Convert TilePlanInterface options (InterceptionOptionInfo, etc.) to ExternalPlanOption
        for inclusion in the MKCP solver.

        preserve_pricing_baselines keeps econ-ineligible externals as
        metadata-only wrappers (empty tile_set) so _solve_grouped_knapsack can
        still register them as freed-turn pricing baselines; direct unit-test
        callers that omit it see only solver-eligible externals.
        """
        external_options: list[ExternalPlanOption] = []
        group_id = 1000000  # Start external groups at high number to avoid collision with flow groups

        for opt in additional_options:
            if opt is None:
                continue
            required_launch = isinstance(opt, FogInterceptLaunchOption)
            # A deferred launch must fit its work after its legal start; slack before
            # then remains available for compatible work in the same solve.
            if isinstance(opt, LaunchPlanOption):
                launchWait = max(0, opt.launch_turn - self.map.turn)
                if opt.length > self.map.remainingCycleTurns - launchWait:
                    continue
            # Skip options that exceed turn budget
            total_turns = opt.length + opt.requiredDelay
            if total_turns > turns:
                if self.log_debug:
                    logbook.info(
                        f"External option skipped over budget: type={type(opt).__name__} "
                        f"turns={total_turns} budget={turns} econ={opt.econValue:.2f} plan={opt}")
                continue

            # Skip options with no economic value
            if opt.econValue <= 0 and not required_launch:
                if self.log_debug:
                    logbook.info(
                        f"External option skipped non-positive econ: type={type(opt).__name__} "
                        f"turns={total_turns} econ={opt.econValue:.2f} plan={opt}")
                continue

            # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
            # cheap unconditional value gate before the threat-block scan; pricing
            # mode keeps even raw-ineligible externals so penalization below can
            # determine which were valid pricing baselines.
            if not preserve_pricing_baselines and not (
                    required_launch or _is_eligible_knapsack_option(total_turns, opt.econValue, turns)):
                continue

            if self._is_plan_blocked_by_threat_blocking_tiles(opt):
                if self.log_debug:
                    logbook.info(
                        f"External option skipped threat block violation: type={type(opt).__name__} "
                        f"turns={total_turns} econ={opt.econValue:.2f} plan={opt}")
                continue

            # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_threat_adjacent_to_vacated_tile:
            # Price enemy-recapture exposure into the solver input so an
            # option that vacates/captures a tile next to an enemy stack that
            # can efficiently recapture it loses its group slot to an equally
            # priced safe option. Only the wrapper value is adjusted -
            # opt.econValue stays raw because option objects are shared and
            # reused across multiple expansion passes (a stored penalty would
            # accumulate), and postPathEvalFunction re-applies the same fresh
            # penalty when the plan is selected downstream.
            recapture_penalty = ExpandUtils.get_tile_plan_recapture_penalty(self.map, opt, self.map.player_index)
            penalized_econ = opt.econValue - recapture_penalty
            if penalized_econ <= 0 and not required_launch:
                if self.log_debug:
                    logbook.info(
                        f"External option skipped non-positive penalized econ: type={type(opt).__name__} "
                        f"turns={total_turns} econ={opt.econValue:.2f} penalty={recapture_penalty:.2f} plan={opt}")
                continue

            # Post-recapture econ <= 0 was never even a baseline; econ-ineligible
            # but positive externals only survive as metadata wrappers (the
            # solver feed rejects them into pricing_baselines downstream), so
            # skip building the tile footprint we would never use.
            eligible = required_launch or _is_eligible_knapsack_option(total_turns, penalized_econ, turns)
            if not eligible and not preserve_pricing_baselines:
                continue

            # Get tile set for conflict detection
            tile_set = frozenset() if not eligible else frozenset(
                opt.tileSet if isinstance(opt, FogInterceptLaunchOption) else opt.tileList)
            external_value = int(1000 * penalized_econ) - total_turns
            if self.log_debug:
                logbook.info(
                    f"External option converted: group={group_id} type={type(opt).__name__} "
                    f"turns={total_turns} value={external_value} econ={penalized_econ:.2f} "
                    f"penalty={recapture_penalty:.2f} density={penalized_econ / max(total_turns, 1):.3f} "
                    f"tiles={sorted((t.x, t.y) for t in tile_set)} plan={opt}")

            external_options.append(ExternalPlanOption(
                plan=opt,
                turns=total_turns,
                econ_value=penalized_econ,
                tile_set=tile_set,
                group_id=group_id
            ))
            group_id += 1

        # Tests/test_CityGather.py::CityGatherTests.test_should_prioritize_city_capture_over_continuing_expansion:
        # A stage that cannot win contact is a fallback, not a reason to reserve
        # the army and turns of an executable city bid. Check after the budget,
        # value, and threat-block gates, not against speculative city targets.
        if (any(isinstance(option.plan, FogInterceptLaunchOption) and option.plan.is_staging
                for option in external_options)
                and any(option.plan.requiredDelay == 0 and not isinstance(option.plan, LaunchPlanOption)
                        and any(tile.isCity and not self.map.is_tile_on_team(tile, self.team)
                                for tile in option.tile_set)
                        for option in external_options)):
            external_options = [option for option in external_options
                                if not isinstance(option.plan, FogInterceptLaunchOption) or not option.plan.is_staging]

        return external_options

    def _is_plan_blocked_by_threat_blocking_tiles(self, plan: TilePlanInterface) -> bool:
        if not self.threat_blocking_tiles:
            return False

        moves = plan.get_move_list()
        if len(moves) == 0:
            first_move = plan.get_first_move()
            if first_move is not None:
                moves = [first_move]

        for move in moves:
            if move is None:
                continue
            block_info = self.threat_blocking_tiles.get(move.source, None)
            if block_info is None:
                continue
            if move.dest in block_info.blocked_destinations:
                # If the source tile has excess army beyond what's needed to block,
                # allow the move (the excess can be moved while still leaving enough to block)
                source_army = self._get_tile_army(move.source)
                if source_army > block_info.amount_needed_to_block:
                    continue
                return True

        return False

    def _prune_tile_plan_options_for_knapsack(
            self,
            options: list[GenericTilePlanOption],
            option_groups: list[int],
            turn_budget: int,
            freed_turn_price: float,
            value_multiple: int,
            enemy_core_sink: EnemyCoreSinkConfig | None = None,
    ) -> list[GenericTilePlanOption]:
        """
        Greedily prune the tile-plan knapsack option feed before it reaches the solver.

        Tests/test_Expansion.py::ExpansionTests.test_should_solve_expansion_cpsat_knapsack_quickly:
        live xUwXxTT5O t200+ regressed from ~0.01s to ~0.2s CP-SAT solves per turn
        because deep gather/capture prefix enumeration feeds ~750 options producing
        ~16K tile-mutex pairs, where the old input was ~150 options. Layers applied
        in order:

        1. Infeasible: weight > turn_budget can never be chosen by the solver.
        2. Non-positive objective can never raise the maximized sum.
        3. Identical tile footprints are pure duplicates - keep the best objective
           (then cheapest) for each distinct tile set.
        4. Per-group dominance: option a dominates b when a costs no more turns,
           scores at least as well, and uses a subset of b's tiles. Any solution
           containing b can swap in a - same MCKP group, strictly fewer tile
           conflicts, no worse weight or objective - so b is provably never
           optimal. Externals are exempt: their plan semantics (intercepts etc.)
           outlive the econ objective this ranks by.
        5. Greedy per-group cap at KNAPSACK_TILE_PLAN_OPTIONS_PER_GROUP_LIMIT:
           keeps the two cheapest survivors (slack fillers for a nearly-spent
           budget), the top objectives (the deep drives the solver usually
           actually picks), and the densest value-per-turn entries (efficient
           mid-range plans).

        Objective values are computed on the unpruned set so freed-turn excess
        pricing baselines match what an unpruned solver feed would see.

        @param options: tile-plan options in item order.
        @param option_groups: parallel MCKP group id per option.
        @param turn_budget: turn weight budget the solver enforces.
        @param freed_turn_price: econ price per excess turn for the objective.
        @param value_multiple: integer scaling for objective coefficients.
        @return: the surviving option list (subset of options, order preserved).
        """
        # UnitTests/test_FlowExpansion.py::test_should_use_all_of_your_fucking_army_what_the_actual_fucking_fuck:
        # with freed-turn pricing active, weight/value-ineligible entries never
        # reach this feed (hard-pruned in _solve_grouped_knapsack) and rejected
        # entries are retained separately as pricing_baselines, so objective
        # coefficients still match an unpruned feed. The prune itself stays
        # bypassed because dropping an accepted option can still remove a
        # same-source baseline and rewrite survivors' objective coefficients.
        if freed_turn_price > 0.0:
            return options
        objective_values: list[int] = _get_tile_plan_option_objective_values(options, value_multiple, freed_turn_price)
        is_external: list[bool] = [isinstance(option.item, ExternalPlanOption) for option in options]
        tile_set_keys: list[frozenset[Tile]] = [frozenset(option.tileSet) for option in options]
        keep: list[bool] = [True] * len(options)

        for index, option in enumerate(options):
            if option.length > turn_budget:
                keep[index] = False
            elif objective_values[index] <= 0 and not (
                    isinstance(option.item, ExternalPlanOption)
                    and isinstance(option.item.plan, FogInterceptLaunchOption)):
                keep[index] = False

        # Identical physical footprints produce identical conflicts; only the
        # best scoring variant can ever be worth picking.
        # Identical-footprint dedup. When the core sink is active the key includes the
        # core-attacking flag and meeting bucket, and core-attacking footprints keep every
        # Pareto-undominated (objective, core_surplus_army) pair so a higher-surplus
        # variant is never dropped in favor of a denser low-army poke.
        key_to_indices: dict[typing.Any, list[int]] = {}
        for index, option in enumerate(options):
            if not keep[index] or is_external[index]:
                continue
            if enemy_core_sink is not None:
                key = (tile_set_keys[index], option.attacks_enemy_core, option.core_meeting_turn)
            else:
                key = tile_set_keys[index]
            key_to_indices.setdefault(key, []).append(index)
        for key, member_indices in key_to_indices.items():
            if len(member_indices) == 1:
                continue
            is_core_group = enemy_core_sink is not None and options[member_indices[0]].attacks_enemy_core
            if not is_core_group:
                best_index = member_indices[0]
                for index in member_indices[1:]:
                    if (objective_values[index], -options[index].length) > (objective_values[best_index], -options[best_index].length):
                        best_index = index
                for index in member_indices:
                    if index != best_index:
                        keep[index] = False
            else:
                for index in member_indices:
                    if not keep[index]:
                        continue
                    for other in member_indices:
                        if other == index or not keep[other]:
                            continue
                        dominates = (
                            objective_values[other] >= objective_values[index]
                            and options[other].core_surplus_army >= options[index].core_surplus_army
                            and (objective_values[other] > objective_values[index]
                                 or options[other].core_surplus_army > options[index].core_surplus_army
                                 or options[other].length < options[index].length))
                        if dominates:
                            keep[index] = False
                            break

        group_member_indices: dict[int, list[int]] = {}
        for index in range(len(options)):
            if keep[index] and not is_external[index]:
                group_member_indices.setdefault(option_groups[index], []).append(index)

        # Dominance sweep. Cross-kind domination is impossible (the core-attacking
        # flags must match), so each group is partitioned once into non-core / core
        # members and only same-kind pairs are scanned, with flat precomputed arrays
        # and the cheap scalar checks ordered before the subset test. The pairwise
        # domination relation is identical to the naive O(k^2) scan.
        opt_lengths = [option.length for option in options]
        if enemy_core_sink is not None:
            opt_attacks_core = [option.attacks_enemy_core for option in options]
            opt_surpluses = [option.core_surplus_army for option in options]
            opt_sink_reqs = [enemy_core_sink.sink_by_meeting_turn.get(option.core_meeting_turn, 0)
                             for option in options]
        else:
            opt_attacks_core = [False] * len(options)
            opt_surpluses = [0] * len(options)
            opt_sink_reqs = [0] * len(options)

        for member_indices in group_member_indices.values():
            member_indices.sort(key=lambda i: opt_lengths[i])
            if enemy_core_sink is not None:
                partitions = [
                    [i for i in member_indices if not opt_attacks_core[i]],
                    [i for i in member_indices if opt_attacks_core[i]],
                ]
            else:
                partitions = [member_indices]
            for part in partitions:
                part_is_core = enemy_core_sink is not None and len(part) > 0 and opt_attacks_core[part[0]]
                for b_pos in range(len(part)):
                    b = part[b_pos]
                    if not keep[b]:
                        continue
                    b_objective = objective_values[b]
                    b_set = tile_set_keys[b]
                    b_surplus = opt_surpluses[b]
                    b_sink = opt_sink_reqs[b]
                    b_length = opt_lengths[b]
                    b_set_len = len(b_set)
                    for a in part[:b_pos]:
                        # a precedes b in weight order, so a.length <= b.length.
                        if not keep[a]:
                            continue
                        if objective_values[a] < b_objective:
                            continue
                        if part_is_core and not (opt_surpluses[a] >= b_surplus and opt_sink_reqs[a] <= b_sink):
                            continue
                        if (tile_set_keys[a] <= b_set
                                and (objective_values[a] > b_objective
                                     or opt_lengths[a] < b_length
                                     or len(tile_set_keys[a]) < b_set_len)):
                            keep[b] = False
                            break

        for member_indices in group_member_indices.values():
            survivors = [i for i in member_indices if keep[i]]
            if len(survivors) <= KNAPSACK_TILE_PLAN_OPTIONS_PER_GROUP_LIMIT:
                continue
            survivors.sort(key=lambda i: (options[i].length, -objective_values[i]))
            # Tests/test_Expansion.py::ExpansionTests.test_should_solve_expansion_cpsat_knapsack_quickly:
            # survivors within a group are mutually exclusive anyway (same tiles),
            # so the solver only ever wants the best-value plan it can afford per
            # group: keep the two cheapest entries (slack fillers when the budget
            # is nearly spent), the top objectives (the deep drives the solver
            # usually actually picks - UnitTests/test_FlowExpansion.py::
            # test_should_not_attack_with_general_first_when_could_easily_spend_
            # everything_in_one_round dies when they are stride-dropped), and the
            # densest value-per-turn entries (efficient mid-range plans).
            kept: set[int] = set(survivors[:2])
            for i in sorted(survivors, key=lambda i: (-objective_values[i], options[i].length)):
                if len(kept) >= KNAPSACK_TILE_PLAN_OPTIONS_PER_GROUP_LIMIT - 2:
                    break
                kept.add(i)
            for i in sorted(survivors, key=lambda i: (-objective_values[i] / max(options[i].length, 1), options[i].length)):
                if len(kept) >= KNAPSACK_TILE_PLAN_OPTIONS_PER_GROUP_LIMIT:
                    break
                kept.add(i)
            if enemy_core_sink is not None:
                # Reserve up to 2 additional slots beyond the cap for the highest-surplus
                # core-attacking survivors so the solver can price a larger launch's
                # reduced shortfall or extra follow-ups.
                core_survivors = [i for i in survivors if options[i].attacks_enemy_core]
                if core_survivors:
                    def solo_satisfies(idx: int) -> bool:
                        return options[idx].core_surplus_army >= enemy_core_sink.sink_by_meeting_turn.get(
                            options[idx].core_meeting_turn, 0)
                    ranked_core = sorted(
                        core_survivors,
                        key=lambda i: (not solo_satisfies(i), -options[i].core_surplus_army, options[i].length))
                    extra = 0
                    for i in ranked_core:
                        if extra >= 2:
                            break
                        if i not in kept:
                            kept.add(i)
                            extra += 1
            for i in survivors:
                if i not in kept:
                    keep[i] = False

        kept_options = [option for index, option in enumerate(options) if keep[index]]
        logbook.info(
            f'Knapsack tile-plan option prune: {len(options)} -> {len(kept_options)} '
            f'options (budget={turn_budget}, groups={len(group_member_indices)})')
        return kept_options

    def _get_freed_turn_price(self) -> float:
        # Tests/test_Expansion.py::ExpansionTests.test_should_flow_edge_2_to_close_neutral_not_march_8_tiles_to_8_2:
        # econ price per *excess* queue turn a plan occupies vs the
        # shortest same-army-source alternative that spends comparable
        # army (see GatherCaptureGroupKnapsacker._get_tile_plan_option_objective_values),
        # scaled by the 85th-percentile owned tile army. On an early
        # board of 1s a freed queue turn immediately funds fresh general
        # production (and earlier enemy-land army sinking), so short
        # plans that spend all their army can outbid slightly-higher-econ
        # long ones; on a developed board (pct85 >= 3) large stacks make
        # the queue turn itself the resource and the price phases out.
        # Linear between: pct85=1 -> 0.45, pct85=3 -> 0.
        ownedArmies: list[int] = sorted(
            tile.army
            for tile in self.map.players[self.map.player_index].tiles)
        pct85Army: int = ownedArmies[min(len(ownedArmies) - 1, int(0.85 * len(ownedArmies)))] if len(ownedArmies) > 0 else 0
        freedTurnPrice: float = 0.45 * max(0.0, min(1.0, (3.0 - pct85Army) / 2.0))
        if self.log_debug:
            logbook.info(f'Grouped knapsack freed-turn price={freedTurnPrice:.3f}/turn (pct85 owned tile army={pct85Army})')
        return freedTurnPrice

    def _get_flow_entry_army_source(
            self, enriched: EnrichedFlowTurnsEntry, friendly_island_id: int,
    ) -> tuple[int | None, float]:
        """Return the dominant friendly army-pool key and movable spend for freed-turn pricing."""
        gather_flow_nodes = enriched.gather_entry.included_friendly_flow_nodes
        # Tests/test_Expansion.py::ExpansionTests.test_should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s:
        # a partial-spend capture (e.g. a 1-turn stub with required_army=2 off a 9-army tile)
        # must report army_spent=2.0, not the whole gather pool 8.0, so it cannot serve as the
        # full-deployment baseline that excuses a full-deploy capture plan's excess turns.
        required_army = float(enriched.capture_entry.required_army)
        if gather_flow_nodes:
            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_expand_sanely_till_end_of_round:
            # the deepest upstream node may only be a conduit 1/2 chain feeding the real
            # attacking stack. Price the plan against the dominant contributed army pool so
            # adding those inefficient upstream gathers cannot escape freed-turn pricing.
            if enriched.gather_entry.primary_army_source_island_id is not None:
                return (enriched.gather_entry.primary_army_source_island_id,
                        min(enriched.gather_entry.primary_army_source_spent, required_army))

            # Compatibility fallback for hand-built lookup entries in lightweight unit tests;
            # generated gather entries carry exact primary-source metadata from Phase 2.
            best_island: TileIsland | None = None
            best_contribution: int = 0
            for flow_node in gather_flow_nodes:
                contribution = sum(
                    self._get_friendly_tile_gather_contribution(tile)
                    for tile in flow_node.island.tiles_by_army)
                if contribution > best_contribution:
                    best_island = flow_node.island
                    best_contribution = contribution
            if best_island is not None:
                return best_island.unique_id, min(float(best_contribution), required_army)

            island = gather_flow_nodes[-1].island
            return island.unique_id, float(min(island.sum_army, enriched.gather_entry.gathered_army, enriched.capture_entry.required_army))
        island = self.island_builder.tile_islands_by_unique_id.get(friendly_island_id)
        if island is None:
            return None, 0.0
        return island.unique_id, float(min(island.sum_army, enriched.capture_entry.required_army))

    def _get_external_option_army_source(self, option: ExternalPlanOption) -> tuple[int | None, float]:
        """Return the dominant run-start army-pool key and movable spend for an external plan."""
        first_move = option.plan.get_first_move()
        if first_move is None:
            return None, 0.0
        source = first_move.source

        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_expand_sanely_till_end_of_round:
        # multi-run externals can put a small adjacent capture before the main stack's
        # continuation. The first move alone is not the army pool being committed; use the
        # largest run-start source so the main stack remains the priced army source.
        flow_paths = option.plan.flow_paths
        if flow_paths:
            run_sources = [run[0].source for run in flow_paths if run]
            if run_sources:
                source = max(run_sources, key=lambda tile: tile.army - 1)
        elif isinstance(option.plan, MoveListPath):
            run_sources: list[Tile] = [
                run[0].source
                for run in _contiguous_move_runs(option.plan.get_move_list())
            ]
            if run_sources:
                source = max(run_sources, key=lambda tile: tile.army - 1)

        island = self.island_builder.tile_island_lookup.raw[source.tile_index] if self.island_builder is not None else None
        if island is None:
            return -source.tile_index - 1, float(source.army - 1)
        return island.unique_id, float(min(island.sum_army, source.army - 1))

    def _preselect_knapsack_options(
            self,
            options: list[GenericTilePlanOption],
            option_groups: list[int],
            turn_budget: int,
            freed_turn_price: float,
            pricing_baselines: list[GenericTilePlanOption],
            view_info: ViewInfo | None = None,
    ) -> tuple[list[int], list[int], int]:
        """Return fixed option indices, exact-solve candidates, and unused turns."""
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_expansion_turn_601_in_large_ffa
        # + UnitTests/FlowExpansionSubtests/test_FlowExpansion_GreedyKnapsack.py:
        # small boards and the legacy budget keep the original unfiltered feed.
        if turn_budget <= min(EXTREME_KNAPSACK_MIN_TURNS, GREEDY_CUTOFF_POINT):
            return [], list(range(len(options))), turn_budget
        with self.perf_timer.begin_move_event('FE phase4 rank options'):
            densities = [opt.econValue / max(1, opt.length) for opt in options]
            use_extremes = (turn_budget > EXTREME_KNAPSACK_MIN_TURNS
                            and any(value > SUPER_EXTREME_VALUE_PER_TURN for value in densities))
            use_greedy = turn_budget > GREEDY_CUTOFF_POINT and len(options) > GREEDY_OPTION_COUNT_THRESHOLD
            if not use_extremes and not use_greedy:
                return [], list(range(len(options))), turn_budget
            ranked = sorted(range(len(options)), key=densities.__getitem__, reverse=True)
            variant_groups = option_groups.copy()
            for index, opt in enumerate(options):
                item = opt.item
                if (isinstance(item, ExternalPlanOption) and isinstance(item.plan, InterceptionOptionInfo)
                        and item.plan.intercept is not None):
                    # The existing interception object groups its length variants, including clones.
                    variant_groups[index] = -id(item.plan.intercept)
            # Overlap is only free on our own 1-army tiles and owned cities/generals;
            # two captures of the same enemy/neutral city must stay mutually exclusive.
            reusable_tiles = {
                tile for tile in self.map.tiles_by_index
                if tile is not None and tile.player >= 0 and self.map.is_tile_on_team(tile, self.team)
                and (tile.isCity or tile.isGeneral or tile.army <= 1)
            }

        fixed: list[int] = []
        fixed_groups: set[int] = set()
        used_tiles: set[Tile] = set()
        blocked_tiles: set[Tile] = set()
        used_army_sources: set[int] = set()
        excluded: set[int] = set()
        turns_left = turn_budget

        def include(index: int) -> None:
            nonlocal turns_left
            opt = options[index]
            fixed.append(index)
            fixed_groups.add(variant_groups[index])
            used_tiles.update(opt.tileSet)
            blocked_tiles.update(opt.tileSet - reusable_tiles)
            if opt.army_source_key is not None:
                used_army_sources.add(opt.army_source_key)
            turns_left -= opt.length

        def compatible(index: int) -> bool:
            opt = options[index]
            return (opt.length <= turns_left and variant_groups[index] not in fixed_groups
                    and opt.tileSet.isdisjoint(blocked_tiles)
                    and (opt.army_source_key not in used_army_sources or opt.tileSet.isdisjoint(used_tiles)))

        if use_extremes:
            with self.perf_timer.begin_move_event('FE phase4 extreme knapsack'):
                extreme_groups = {variant_groups[i] for i in ranked if densities[i] > EXTREME_VALUE_PER_TURN}
                shortlist = [i for i in ranked if densities[i] > EXTREME_VARIANT_MIN_VALUE_PER_TURN
                             and variant_groups[i] in extreme_groups]
                solve_indices = shortlist
                # Tests/test_Expansion.py::ExpansionTests.test_should_bound_expansion_turn_601_in_large_ffa:
                # capture-city prefix variants flood the extreme shortlist (1000+
                # options of the same kind on t601), so an oversized zero-price
                # shortlist first goes through the existing per-group
                # representative cap - the same prune the exact feed uses. It
                # shrinks each group's near-duplicate variants while leaving
                # external intercept variants alone (each carries a unique
                # solver group and is exempt from the group caps anyway).
                if len(shortlist) > GREEDY_OPTION_COUNT_THRESHOLD and freed_turn_price == 0.0:
                    with self.perf_timer.begin_move_event('FE phase4 prune extreme shortlist'):
                        shortlist_options = [options[i] for i in shortlist]
                        pruned_options = self._prune_tile_plan_options_for_knapsack(
                            shortlist_options, [variant_groups[i] for i in shortlist], turn_budget,
                            freed_turn_price, ITERATIVE_EXPANSION_EN_CAP_VAL)
                        kept_ids = {id(option) for option in pruned_options}
                        solve_indices = [i for i in shortlist if id(options[i]) in kept_ids]
                result = solve_tile_plan_options(
                    options=[_dc_replace(options[i], mutex_group=variant_groups[i]) for i in solve_indices],
                    turn_budget=turn_budget,
                    solver=self.plan_solver,
                    value_multiple=ITERATIVE_EXPANSION_EN_CAP_VAL,
                    perf_timer=self.perf_timer,
                    cp_sat_config=_get_cp_sat_config(),
                    freed_turn_price=freed_turn_price,
                    pricing_baselines=options + pricing_baselines if freed_turn_price > 0.0 else (),
                )
                for index in result.chosen_indices:
                    include(solve_indices[index])
                if fixed:
                    excluded.update(shortlist)
                    if view_info is not None:
                        view_info.add_info_line(f'FE extreme: {len(fixed)} plans, {turn_budget - turns_left}t')
                    logbook.info(f'FE extreme knapsack: {len(shortlist)} -> {len(solve_indices)} candidates, {turns_left}t left')

        with self.perf_timer.begin_move_event('FE phase4 filter fixed conflicts'):
            remainder = [i for i in range(len(options)) if i not in excluded and compatible(i)] if fixed else list(range(len(options)))
        if turns_left > GREEDY_CUTOFF_POINT and len(remainder) > GREEDY_OPTION_COUNT_THRESHOLD:
            with self.perf_timer.begin_move_event('FE phase4 greedy fill'):
                available = set(remainder)
                original_turns_left = turns_left
                original_fixed_count = len(fixed)
                for index in ranked:
                    if turns_left <= GREEDY_CUTOFF_POINT:
                        break
                    if index in available and compatible(index):
                        include(index)
                if len(fixed) > original_fixed_count:
                    count = len(fixed) - original_fixed_count
                    used_turns = original_turns_left - turns_left
                    if view_info is not None:
                        view_info.add_info_line(f'FE greedy: {count} plans, {used_turns}t')
                    exact_options = [i for i in remainder if compatible(i)]
                    logbook.info(f'FE greedy fill: {len(remainder)} -> {len(exact_options)} candidates, {turns_left}t left')
                    remainder = exact_options
        return fixed, remainder, turns_left

    def _solve_grouped_knapsack(
        self,
        lookup_tables: list[FlowArmyTurnsLookupTable],
        turn_budget: int,
        external_options: list[ExternalPlanOption] | None = None,
        *,
        freed_turn_price: float | None = None,
        view_info: ViewInfo | None = None,
        allow_pre_filter: bool = True,
    ) -> dict:
        """
        Phase 4: Solve grouped knapsack for turn budget, respecting tile-use mutex.

        Includes external options (intercepts, etc.) alongside flow-based options.

        ===========================================================================
        Multi-pair tile mutex problem
        ===========================================================================
        Different border pairs can share tiles in two ways:
        (a) Friendly gather chains — a passthrough tile that the max-flow solution
            forwards army through toward both target T1 and target T2 produces two
            pairs F->T1 and F->T2 whose gather chains both consume F's army.
        (b) Target capture chains — a downstream neutral/enemy island (e.g. 2064)
            can appear in the capture stream of two different border pairs (e.g.
            2041->2011 and 2036->2009), causing _materialize_plans to assign the
            same physical tiles to both plans.
        The base MCKP treats every candidate item as independent and can therefore
        double-spend the same tile across two chosen items.

        Required behaviour: among items chosen from DIFFERENT border-pair groups,
        no two may share a friendly island in their gather chains OR a target island
        in their capture chains. Items WITHIN the same group are already mutex via
        standard MCKP.

        ===========================================================================
        Approaches considered
        ===========================================================================

        (1) Greedy + conflict-repair  *** OLD IMPLEMENTATION ***
            Run MCKP unchanged. Inspect chosen items for cross-group friendly-island
            overlap. For each conflicting pair, blacklist the lower-density item
            from the input set and re-run MCKP. Iterate until MCKP output is
            conflict-free. The "greedy" decision is only the choice of which item
            to remove from the input set; MCKP itself remains optimal on each
            reduced set. Fast (sub-ms) and converges in a small number of
            iterations because each pass removes at least one item from candidacy.
            Heuristic: not guaranteed globally optimal (a different combination
            of pair-internal items might score higher than the greedy reductions
            allow), but in practice resolves the realistic conflict patterns.

        (2) Multi-dimensional DP
            Add one knapsack dimension per shared friendly island, each with
            capacity 1, weight 1 if the item consumes that island else 0. Cost
            is O(N * T * 2^S) where S = number of shared friendly islands.
            Optimal but blows up when many islands fork into multiple pairs.
            Could be wrapped with a fallback to (1) once S exceeds a threshold.

        (3) ILP via scipy.optimize.milp / PuLP
            Encode the constrained MCKP as a 0/1 integer linear program: one
            binary per item, sum<=1 per group, sum<=1 per shared friendly island,
            sum(weight) <= turn_budget, maximise sum(value). Always optimal but
            adds an external solver dependency and is the slowest option.

        (4) Pure greedy without MCKP
            Sort items by value-density and walk the list, picking each item
            whose group is unused and whose friendly islands are unconsumed. No
            DP at all. Even faster than (1) but loses MCKP's tradeoff search
            within a group entirely.
        ===========================================================================
        """
        items: list[EnrichedFlowTurnsEntry | ExternalPlanOption] = []
        groups: list[int] = []
        weights: list[int] = []
        values: list[int] = []
        econ_values: list[float] = []
        # Per-item set of friendly island ids consumed by the gather chain.
        # Used by the conflict-repair pass below.
        friendly_island_sets: list[frozenset[int]] = []
        # Per-item set of target island ids consumed by the capture chain.
        # Two items from different groups that share a target island would
        # produce duplicate tile captures and must also be treated as conflicts.
        target_island_sets: list[frozenset[int]] = []
        item_tile_sets: list[frozenset[Tile]] = []
        # Tests/test_Expansion.py::ExpansionTests.test_should_flow_edge_2_to_close_neutral_not_march_8_tiles_to_8_2:
        # per-item army-source metadata for freed-turn excess-length pricing in the
        # tile-plan objective. The key identifies the friendly army pool the option
        # primarily draws from (the dominant contributed gather island, or the border
        # friendly island when nothing is gathered upstream); army_spents is how much of that pool
        # the option deploys, so only same-pool alternatives that spend comparable
        # army can serve as each other's shortest-plan baseline.
        army_source_keys: list[int | None] = []
        army_spents: list[float] = []
        enemy_captures_list: list[int] = []
        # Enemy-side core fog risk metadata per item.
        attacks_core_list: list[bool] = []
        core_surplus_list: list[int] = []
        core_meeting_list: list[int] = []
        core_sink_active: bool = (self.enemy_core_sink is not None
                                  and bool(self.enemy_core_play_area)
                                  and any(s > 0 for s in self.enemy_core_sink.sink_by_meeting_turn.values()))
        # Track which items are external options (index -> True)
        is_external_item: dict[int, bool] = {}
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
        # candidates rejected by the hard weight/value gates never enter the
        # solver feed; with freed-turn pricing active they survive only as
        # metadata baselines so objective coefficients still match an unpruned
        # feed (their empty tileSet is never used for conflicts).
        pricing_baselines: list[GenericTilePlanOption] = []
        invalid_weight_count: int = 0
        nonpositive_count: int = 0
        low_density_count: int = 0
        # The legacy grouped-MKCP path and repro logging still consume the
        # island-id conflict sets; the tile-plan solver path conflicts on tiles.
        need_island_sets: bool = (self.plan_solver == PlanSolver.MkcpPlusGreedyConflictResolution
                                  or OUTPUT_KNAPSACK_TEST_REPRO_LOGS)
        # The legacy objective never used freed-turn pricing; direct callers
        # that omit the argument get the same live-computed price
        # get_expansion_options passes in.
        if self.plan_solver == PlanSolver.MkcpPlusGreedyConflictResolution:
            freedTurnPrice: float = 0.0
        elif freed_turn_price is not None:
            freedTurnPrice = freed_turn_price
        else:
            freedTurnPrice = self._get_freed_turn_price()
        price_active: bool = freedTurnPrice > 0.0
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_expansion_turn_601_in_large_ffa
        # + UnitTests/FlowExpansionSubtests/test_FlowExpansion_GreedyKnapsack.py:
        # the pre-knapsack selection's shared-army-pool safeguard needs real
        # army-source metadata on survivors even when freed-turn pricing is
        # inactive; rejected entries still only become baselines when priced.
        need_army_sources: bool = price_active or (
            allow_pre_filter and turn_budget > min(EXTREME_KNAPSACK_MIN_TURNS, GREEDY_CUTOFF_POINT))

        goodLookupTables = []
        groupLookup: dict[FlowBorderPairKey, int] = {}
        groupLookupByFriendlyIsland: dict[int, list[int]] = {}
        group_subsets: dict[int, set[int]] = {}
        groupIdx = 0
        for lookup_table in lookup_tables:
            if not lookup_table.enriched_capture_entries:
                continue

            goodLookupTables.append(lookup_table)
            groupLookup[lookup_table.border_pair] = groupIdx
            groupLookupByFriendlyIsland.setdefault(lookup_table.border_pair.friendly_island_id, []).append(groupIdx)
            group_subsets[groupIdx] = {
                lookup_table.border_pair.friendly_island_id,
                lookup_table.border_pair.target_island_id,
            }
            groupIdx += 1

        _flow_score_event = self.perf_timer.begin_move_event('FE phase4 score flow candidates')
        # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
        # precompute each tile's enemy 3+ neighbors once so the per-entry
        # recapture-penalty scan below only pays for tiles a plan actually uses.
        enemy_neighbors_by_tile: dict[Tile, tuple[Tile, ...]] = {}
        for tile in self.map.tiles_by_index:
            if tile is None:
                continue
            enemy_adjacent = tuple(
                adj for adj in tile.movable
                if adj.player >= 0 and adj.army >= 3
                and not self.map.is_tile_on_team_with(adj, self.map.player_index))
            if enemy_adjacent:
                enemy_neighbors_by_tile[tile] = enemy_adjacent

        for lookup_table in sorted(goodLookupTables, key=lambda t: groupLookup[t.border_pair]):
            group_idx = groupLookup[lookup_table.border_pair]
            diag_lookup = self.log_debug and self._is_diag_lookup_table(lookup_table)
            if diag_lookup:
                logbook.warning(
                    f"FE_DIAG_MKCP_GROUP {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)}: "
                    f"group={group_idx} subset={group_subsets[group_idx]} friendlyGroups={groupLookupByFriendlyIsland[lookup_table.border_pair.friendly_island_id]}"
                )
            if self.log_debug:
                logbook.info(f"MKCP group {group_idx}: border pair {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)} "
                             f"with {len(lookup_table.enriched_capture_entries)} entries. Group {group_idx} has {len(group_subsets[group_idx])} lookup tables.")

            for enriched in lookup_table.enriched_capture_entries:
                weight = enriched.turns
                if weight <= 0 or weight > turn_budget:
                    invalid_weight_count += 1
                    continue
                econ = enriched.capture_entry.econ_value
                # Core-sink metadata is populated once in Phase 3 on the enriched entry
                # itself; Phase 4 reads the fields directly instead of recomputing.
                attacks_core = enriched.attacks_enemy_core if core_sink_active else False
                core_surplus = enriched.core_surplus_army if core_sink_active else 0
                core_meeting = enriched.core_meeting_turn if core_sink_active else 0
                # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_threat_adjacent_to_vacated_tile:
                # Solver-side enemy-recapture exposure, same model as the
                # option-level penalty postPathEvalFunction applies: entries
                # that leave plan tiles next to enemy 3+ stacks (or end next
                # to a stack bigger than their remaining army) lose solver
                # value so an equally-priced safe entry wins instead. Only
                # scanned once the cheap value gate already passes.
                if _is_eligible_knapsack_option(weight, econ, turn_budget):
                    econ -= self._get_flow_entry_recapture_penalty(enriched, enemy_neighbors_by_tile)
                # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
                # hard prune - entries that cannot beat the minimum econ-per-turn
                # floor can never be chosen, so they skip the solver feed; with
                # freed-turn pricing active they stay available as baselines.
                if not _is_eligible_knapsack_option(weight, econ, turn_budget):
                    if econ <= 0:
                        nonpositive_count += 1
                    else:
                        low_density_count += 1
                    if price_active:
                        key, spent = self._get_flow_entry_army_source(enriched, lookup_table.border_pair.friendly_island_id)
                        pricing_baselines.append(GenericTilePlanOption(enriched, weight, frozenset(), econ, key, spent, enriched.capture_entry.enemy_captures))
                    continue
                items.append(enriched)
                groups.append(group_idx)
                weights.append(weight)
                values.append(int(1000 * econ) - weight)
                econ_values.append(econ)
                if need_island_sets:
                    friendly_island_sets.append(frozenset(
                        n.island.unique_id for n in enriched.gather_entry.included_friendly_flow_nodes
                    ))
                    target_island_sets.append(frozenset(
                        n.island.unique_id for n in enriched.capture_entry.included_target_flow_nodes
                    ))
                else:
                    friendly_island_sets.append(frozenset())
                    target_island_sets.append(frozenset())
                item_tile_sets.append(frozenset().union(*(
                    n.island.tile_set
                    for n in (
                        *enriched.gather_entry.included_friendly_flow_nodes,
                        *enriched.capture_entry.included_target_flow_nodes,
                    )
                )))
                # Army source for freed-turn excess-length pricing: the dominant
                # contributed gather pool is where this plan's marching stack
                # originates; when the gather chain is empty the border friendly
                # island itself supplies the capture army. Only gathered when
                # pricing or pre-knapsack selection is active; the parallel
                # lists still get placeholders.
                if need_army_sources:
                    key, spent = self._get_flow_entry_army_source(enriched, lookup_table.border_pair.friendly_island_id)
                else:
                    key, spent = None, 0.0
                army_source_keys.append(key)
                army_spents.append(spent)
                enemy_captures_list.append(enriched.capture_entry.enemy_captures)
                attacks_core_list.append(attacks_core)
                core_surplus_list.append(core_surplus)
                core_meeting_list.append(core_meeting)
                if diag_lookup:
                    logbook.warning(
                        f"FE_DIAG_MKCP_ITEM {self._diag_border_pair_anchor(lookup_table.border_pair)}: "
                        f"group={group_idx} weight={enriched.turns} "
                        f"value={int(1000 * enriched.capture_entry.econ_value) - enriched.turns} "
                        f"econ={enriched.capture_entry.econ_value:.2f} "
                        f"density={enriched.combined_value_density:.3f} "
                        f"targets={[self._diag_island_anchor(n.island) for n in enriched.capture_entry.included_target_flow_nodes]} "
                        f"friends={[self._diag_island_anchor(n.island) for n in enriched.gather_entry.included_friendly_flow_nodes]}"
                    )
                if self.log_debug and SHOULD_LOG_MKCP_ITEMS:
                    logbook.info(f"  MKCP item: group={group_idx} weight={enriched.turns} "
                                 f"value={int(1000 * enriched.capture_entry.econ_value)} "
                                 f"(gather={enriched.gather_entry.turns}, capture={enriched.capture_entry.turns})")

        _flow_score_event.__exit__()

        # Add external options (intercepts, etc.) to MKCP with unique group IDs
        if external_options:
            _ext_footprint_event = self.perf_timer.begin_move_event('FE phase4 prepare external footprints')
            for ext_opt in external_options:
                weight = ext_opt.turns
                econ = ext_opt.econ_value
                required_launch = isinstance(ext_opt.plan, FogInterceptLaunchOption)
                attacks_core = False
                core_surplus = 0
                core_meeting = 0
                if core_sink_active:
                    attacks_core, core_surplus, core_meeting = self._get_external_option_core_sink_metadata(ext_opt)
                # Tests/test_Expansion.py::ExpansionTests.test_should_bound_flow_expansion_work_at_round_start_in_large_ffa:
                # same hard weight/value gate as flow entries, applied before any
                # footprint work; econ-infeasible externals with a feasible weight
                # stay available as pricing baselines only.
                if not required_launch and not _is_eligible_knapsack_option(weight, econ, turn_budget):
                    if econ <= 0:
                        nonpositive_count += 1
                    else:
                        low_density_count += 1
                    if price_active and 0 <= weight <= turn_budget:
                        key, spent = self._get_external_option_army_source(ext_opt)
                        pricing_baselines.append(GenericTilePlanOption(ext_opt, weight, frozenset(), econ, key, spent, sum(1 for tile in ext_opt.tile_set if tile.player != -1 and self.map.team_ids_by_player_index[tile.player] != self.team)))
                    continue
                idx = len(items)
                items.append(ext_opt)
                groups.append(ext_opt.group_id)
                weights.append(weight)
                external_value = int(1000 * econ) - weight
                values.append(external_value)
                econ_values.append(econ)
                # Tests/test_Expansion.py::ExpansionTests.test_first_fifty_should_not_do_stupid_stuff_out_of_cave:
                # externals must declare the same island-level conflict footprint as flow entries.
                # Army in an island is a shared pool: a multi-turn plan transiting friendly islands
                # consumes those islands' army even where its exact path skips some tiles, so
                # exact-tile conflict footprints let CP-SAT double-spend the same island army into
                # both the external and overlapping fresh flow entries (physically impossible
                # parallel plans - phantom combined value, worse real execution). Expand the
                # footprint to every tile of every island the plan touches, split friendly vs
                # target exactly like flow gather/capture chains.
                ext_friendly_islands: set[int] = set()
                ext_target_islands: set[int] = set()
                ext_all_tiles: set[Tile] = set()
                # UnitTests/test_FlowExpansion.py::FlowExpansionTests.test_should_use_all_of_your_fucking_army_what_the_actual_fucking_fuck:
                # single-turn externals (leaf capture paths) consume only their exact source tile's
                # army in the turn they execute - they have no future-turn dependency on island
                # army positions, so exact-tile conflicts suffice and island-expanding them would
                # wrongly mutex unrelated plans drawing on the rest of the island, preventing the
                # solver from using all available army. Only multi-turn externals (persisted
                # expansion continuations etc) interact with the island army pool across future
                # turns. Capture tiles are never island-expanded: captures are tile-exact
                # resources (a captured neutral is captured; other plans cannot also capture it,
                # and no army pooling exists on hostile ground).
                # UnitTests/FlowExpansionSubtests/test_FlowExpansion_ExternalOptions.py::ExternalOptionsTests.test_first25_conflicts_only_on_captures:
                # F25 can spend later production from a friendly source another plan uses.
                # Only its captures are exclusive; keep normal plans' army footprints intact.
                captures_only = isinstance(ext_opt.plan, First25ExpansionPlanOption)
                expand_islands = ext_opt.turns > 1 and not captures_only and not isinstance(ext_opt.plan, FogInterceptLaunchOption)
                for tile in ext_opt.tile_set:
                    if captures_only and self.map.is_tile_on_team(tile, self.team):
                        continue
                    island = self.island_builder.tile_island_lookup.raw[tile.tile_index] if self.island_builder is not None else None
                    if island is None or not expand_islands or island.team != self.team:
                        ext_all_tiles.add(tile)
                        if island is not None and island.team != self.team:
                            ext_target_islands.add(island.unique_id)
                        continue
                    ext_friendly_islands.add(island.unique_id)
                    ext_all_tiles.update(island.tile_set)
                if need_island_sets:
                    friendly_island_sets.append(frozenset(ext_friendly_islands))
                    target_island_sets.append(frozenset(ext_target_islands))
                else:
                    friendly_island_sets.append(frozenset())
                    target_island_sets.append(frozenset())
                item_tile_sets.append(frozenset(ext_all_tiles))
                is_external_item[idx] = True
                # Army source for freed-turn excess-length pricing: the dominant
                # run-start pool for multi-run plans, or the first move source for
                # ordinary single-run plans. A move always sends army-1, so that is
                # the plan's draw from the pool capped by pool size. Tiles with no
                # island key on the tile index itself so alternatives from the same
                # tile still compare.
                if need_army_sources:
                    key, spent = self._get_external_option_army_source(ext_opt)
                else:
                    key, spent = None, 0.0
                army_source_keys.append(key)
                army_spents.append(spent)
                enemy_captures_list.append(sum(1 for tile in ext_opt.tile_set if tile.player != -1 and self.map.team_ids_by_player_index[tile.player] != self.team))
                attacks_core_list.append(attacks_core)
                core_surplus_list.append(core_surplus)
                core_meeting_list.append(core_meeting)
                if self.log_debug:
                    logbook.warning(
                        f"FE_DIAG_MKCP_EXTERNAL group={ext_opt.group_id} weight={ext_opt.turns} "
                        f"value={external_value} econ={ext_opt.econ_value:.2f} "
                        f"density={ext_opt.econ_value / max(ext_opt.turns, 1):.3f} "
                        f"type={type(ext_opt.plan).__name__} tiles={sorted((t.x, t.y) for t in ext_opt.tile_set)} "
                        f"plan={ext_opt.plan}"
                    )
            _ext_footprint_event.__exit__()

        rejected_total = invalid_weight_count + nonpositive_count + low_density_count
        if rejected_total > 0:
            logbook.info(
                f'FE hard prune: {len(items) + rejected_total} -> {len(items)} options '
                f'(weight={invalid_weight_count}, nonpositive={nonpositive_count}, low_vt={low_density_count})')

        if not items:
            return {}

        if OUTPUT_KNAPSACK_TEST_REPRO_LOGS:
            pre_group_items: list[GroupedKnapsackPreGroupItem] = []
            for idx, item in enumerate(items):
                if isinstance(item, ExternalPlanOption):
                    pre_group_items.append(GroupedKnapsackPreGroupItem(
                        border_pair=None,
                        external_group_id=item.group_id,
                        is_external=True,
                        weight=weights[idx],
                        value=values[idx],
                        econ_value=econ_values[idx],
                        friendly_island_set=sorted(friendly_island_sets[idx]),
                        target_island_set=sorted(target_island_sets[idx]),
                        item_tile_set=sorted(t.tile_index for t in item_tile_sets[idx]),
                    ))
                else:
                    source_lookup = None
                    for lookup_table in goodLookupTables:
                        if any(item is entry for entry in lookup_table.enriched_capture_entries):
                            source_lookup = lookup_table
                            break
                    pre_group_items.append(GroupedKnapsackPreGroupItem(
                        border_pair=(
                            source_lookup.border_pair.friendly_island_id,
                            source_lookup.border_pair.target_island_id,
                        ),
                        external_group_id=None,
                        is_external=False,
                        weight=weights[idx],
                        value=values[idx],
                        econ_value=econ_values[idx],
                        friendly_island_set=sorted(friendly_island_sets[idx]),
                        target_island_set=sorted(target_island_sets[idx]),
                        item_tile_set=sorted(t.tile_index for t in item_tile_sets[idx]),
                    ))
            pre_group_input = GroupedKnapsackPreGroupInput(
                turn_budget=turn_budget,
                items=pre_group_items,
                max_iterations=32,
            )
            repro = GroupedKnapsackInput(
                turn_budget=turn_budget,
                groups=groups,
                weights=weights,
                values=values,
                econ_values=econ_values,
                friendly_island_sets=[sorted(v) for v in friendly_island_sets],
                target_island_sets=[sorted(v) for v in target_island_sets],
                item_tile_sets=[sorted(t.tile_index for t in v) for v in item_tile_sets],
                is_external_item=is_external_item,
                max_iterations=32,
            )
            expected = solve_grouped_knapsack_input(repro, noLog=True, noLogVerbose=not SHOULD_LOG_ALL_MKCP_ITEMS_SUPER_VERBOSE)
            pre_group_expected = solve_grouped_knapsack_pre_group_input(pre_group_input, noLog=True)
            logbook.warning("FE_KNAPSACK_REPRO_BEGIN")
            logbook.warning(
                f"FE_KNAPSACK_REPRO_EXPECTED chosenWeight={expected.chosen_weight} "
                f"chosenIndices={expected.chosen_indices} "
                f"iterationSummaries={expected.iteration_summaries}"
                "\r\n    def test_grouped_knapsack__logged_repro(self):"
                "\r\n        repro = " + format_pre_group_input_for_test(pre_group_input).replace("\n", "\n        ") +
                "\r\n        result = solve_grouped_knapsack_pre_group_input(repro, noLog=False)"
                f"\r\n        self.assertEqual({pre_group_expected.chosen_weight}, result.chosen_weight)"
                f"\r\n        self.assertEqual({pre_group_expected.chosen_indices}, result.chosen_indices)"
                f"\r\n        self._assert_no_duplicate_repro_item_tile_use([t.item_tile_set for t in repro.items], result.chosen_indices)"
                f"\r\n        self.assertGreaterEqual(sum([t.value for t in repro.items]), 25000)"
                # f"\r\n        self.assertEqual({pre_group_expected.groups}, result.groups)"
                # f"\r\n        self.assertEqual({pre_group_expected.iteration_summaries}, result.iteration_summaries)"
                "\r\nFE_KNAPSACK_REPRO_END")

        def _describe_mkcp_item(item) -> str:
            if isinstance(item, ExternalPlanOption):
                return (
                    f"weight={item.turns} value={item.econ_value:.2f} vt={item.econ_value / max(item.turns, 1):.3f} "
                    f"type={type(item.plan).__name__} external group={item.group_id} "
                    f"plan={item.plan}"
                )
            return (
                f"weight={item.turns} value={item.capture_entry.econ_value:.2f} vt={item.capture_entry.econ_value / max(item.turns, 1):.3f} "
                f"targets={[n.island.unique_id for n in item.capture_entry.included_target_flow_nodes]} "
                f"friends={[n.island.unique_id for n in item.gather_entry.included_friendly_flow_nodes]}"
            )

        if self.plan_solver != PlanSolver.MkcpPlusGreedyConflictResolution:
            with self.perf_timer.begin_move_event(f'{str(self.plan_solver).split(".")[-1]} solve_tile_plan_options'):
                with self.perf_timer.begin_move_event('FE phase4 prepare tile-plan solver input'):
                    # negligible cost
                    tile_plan_options = [
                        GenericTilePlanOption(
                            item=item,
                            length=weights[index],
                            tileSet=item_tile_sets[index],
                            econValue=econ_values[index],
                            army_source_key=army_source_keys[index],
                            army_spent=army_spents[index],
                            enemy_captures=enemy_captures_list[index],
                            attacks_enemy_core=attacks_core_list[index],
                            core_surplus_army=core_surplus_list[index],
                            core_meeting_turn=core_meeting_list[index])
                        for index, item in enumerate(items)
                    ]
                self.last_knapsack_options_before_prune = len(tile_plan_options)
                # Tests/test_Expansion.py::ExpansionTests.test_should_bound_expansion_turn_601_in_large_ffa
                # + UnitTests/FlowExpansionSubtests/test_FlowExpansion_GreedyKnapsack.py:
                # extreme pre-knapsack and greedy fill shrink the exact solver feed
                # on qualifying boards; small boards without a super-extreme option
                # early in the round and bypassed callers keep the original
                # unfiltered feed and item order.
                # FogInterceptLaunchOption competes by value in CP-SAT like any other
                # option (no mandatory selection, no preselect bypass).
                require_launch = False
                # The exact pre-knapsack/greedy fill cannot see the collective
                # core econ adjustment, so leave that choice to the exact solver.
                core_preselect_blocked = core_sink_active and any(attacks_core_list)
                fixed_indices, remainder, exact_budget = (
                    ([], list(range(len(items))), turn_budget)
                    if require_launch or core_preselect_blocked or not allow_pre_filter else
                    self._preselect_knapsack_options(
                        tile_plan_options, groups, turn_budget,
                        freedTurnPrice, pricing_baselines, view_info))
                if fixed_indices or len(remainder) != len(items):
                    exact_feed_options = [tile_plan_options[i] for i in remainder]
                    exact_feed_groups = [groups[i] for i in remainder]
                else:
                    exact_feed_options = tile_plan_options
                    exact_feed_groups = groups
                # Tests/test_Expansion.py::ExpansionTests.test_should_solve_expansion_cpsat_knapsack_quickly:
                # dominance + greedy-cap prune keeps the solver feed near its old
                # ~150-option scale on boards where prefix enumeration explodes.
                with self.perf_timer.begin_move_event('prune_tile_plan_options'):
                    exact_options = self._prune_tile_plan_options_for_knapsack(
                        exact_feed_options,
                        exact_feed_groups,
                        exact_budget,
                        freedTurnPrice,
                        ITERATIVE_EXPANSION_EN_CAP_VAL,
                        enemy_core_sink=self.enemy_core_sink if core_sink_active else None)
                    self.last_knapsack_options_after_prune = len(exact_options)
                chosen_items = [items[i] for i in fixed_indices]
                chosen_indices = fixed_indices.copy()
                max_value = sum(int(round(econ_values[i] * ITERATIVE_EXPANSION_EN_CAP_VAL)) for i in fixed_indices)
                if exact_options:
                    for option in exact_options:
                        if option.attacks_enemy_core:
                            self._set_core_followup_metadata(option)
                    tile_plan_result = solve_tile_plan_options(
                        options=exact_options,
                        turn_budget=exact_budget,
                        solver=self.plan_solver,
                        value_multiple=ITERATIVE_EXPANSION_EN_CAP_VAL,
                        perf_timer=self.perf_timer,
                        cp_sat_config=_get_cp_sat_config(),
                        freed_turn_price=freedTurnPrice,
                        pricing_baselines=(tile_plan_options + pricing_baselines
                                           if fixed_indices and freedTurnPrice > 0.0 else pricing_baselines),
                        enemy_core_sink=self.enemy_core_sink,
                    )
                    chosen_items.extend(tile_plan_result.chosen_items)
                    max_value += tile_plan_result.max_value
                    if self.log_debug:
                        index_by_option_id = {id(tile_plan_options[i]): i for i in remainder}
                        chosen_indices.extend(index_by_option_id[id(exact_options[i])] for i in tile_plan_result.chosen_indices)
                if view_info is not None and fixed_indices:
                    fixed_and_exact_tiles: set[Tile] = set()
                    reused_tiles: set[Tile] = set()
                    by_item_id = {id(item): i for i, item in enumerate(items)}
                    for item in chosen_items:
                        tiles = tile_plan_options[by_item_id[id(item)]].tileSet
                        reused_tiles.update(fixed_and_exact_tiles.intersection(tiles))
                        fixed_and_exact_tiles.update(tiles)
                    if reused_tiles:
                        view_info.add_info_line(f'FE reused {len(reused_tiles)} friendly tiles')
        else:
            grouped_input = GroupedKnapsackInput(
                turn_budget=turn_budget,
                groups=groups,
                weights=weights,
                values=values,
                econ_values=econ_values,
                friendly_island_sets=[sorted(v) for v in friendly_island_sets],
                target_island_sets=[sorted(v) for v in target_island_sets],
                item_tile_sets=[sorted(t.tile_index for t in v) for v in item_tile_sets],
                is_external_item=is_external_item,
                max_iterations=32,
            )
            grouped_result = solve_grouped_knapsack_input(
                grouped_input,
                noLog=not self.log_debug,
                noLogVerbose=not SHOULD_LOG_ALL_MKCP_ITEMS_SUPER_VERBOSE,
                perfTimer=self.perf_timer,
                cp_sat_config=_get_cp_sat_config(),
            )
            chosen_items = [items[index] for index in grouped_result.chosen_indices]
            max_value = grouped_result.max_value
            chosen_indices = grouped_result.chosen_indices

        if self.log_debug:
            total_weight = sum(it.turns for it in chosen_items)
            logbook.info(f"Grouped knapsack: budget={turn_budget}, best_weight={total_weight}, best_value={max_value}, "
                         f"chosen_groups={len(chosen_items)}, chosen_indices={chosen_indices}")
            for chosen_index in chosen_indices:
                logbook.info(
                    f"Grouped knapsack chosen idx={chosen_index}: {_describe_mkcp_item(items[chosen_index])}")

        # Build solution dict keyed by border_pair for easy lookup
        # Use object identity (is) not equality (==) because EnrichedFlowTurnsEntry is a dataclass
        # and two entries from different border pairs could have the same field values
        solution: dict[FlowBorderPairKey | str, EnrichedFlowTurnsEntry | ExternalPlanOption] = {}
        for chosen_item in chosen_items:
            # Handle external options (intercepts, etc.)
            if isinstance(chosen_item, ExternalPlanOption):
                # Store external options with a special key
                solution[f"external_{chosen_item.group_id}"] = chosen_item
                if self.log_debug:
                    logbook.info(f"Grouped knapsack solution: EXTERNAL group={chosen_item.group_id} "
                                 f"weight={chosen_item.turns}, value={chosen_item.econ_value:.2f}, "
                                 f"type={type(chosen_item.plan).__name__}")
                continue

            # Handle flow-based entries
            enriched = chosen_item
            # Find the lookup table this enriched entry belongs to using identity check
            found = False
            for lookup_table in lookup_tables:
                if any(enriched is e for e in lookup_table.enriched_capture_entries):
                    solution[lookup_table.border_pair] = enriched
                    if self.log_debug and self._is_diag_lookup_table(lookup_table):
                        logbook.warning(
                            f"FE_DIAG_MKCP_CHOSEN {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)}: "
                            f"weight={enriched.turns} value={enriched.capture_entry.econ_value:.2f} "
                            f"targets={[self._diag_island_summary(n.island) for n in enriched.capture_entry.included_target_flow_nodes]} "
                            f"friends={[self._diag_island_summary(n.island) for n in enriched.gather_entry.included_friendly_flow_nodes]}"
                        )
                    if self.log_debug:
                        logbook.info(f"Grouped knapsack solution: {self._diag_island_id_anchor(lookup_table.border_pair.friendly_island_id)}->{self._diag_island_id_anchor(lookup_table.border_pair.target_island_id)} "
                                     f"(gather={enriched.gather_entry.turns}, capture={enriched.capture_entry.turns}, "
                                     f"weight={enriched.turns}, value={enriched.capture_entry.econ_value:.2f})")
                    found = True
                    break
            if not found and self.log_debug:
                logbook.info(f"Grouped knapsack WARNING: chosen item not found in any lookup table! "
                             f"(gather={enriched.gather_entry.turns}, capture={enriched.capture_entry.turns})")

        return solution

    def _post_optimize_locally(
        self,
        baseline_solution: dict,
        lookup_tables: list[FlowArmyTurnsLookupTable],
        turn_budget: int,
        external_options: list[ExternalPlanOption] | None = None
    ) -> dict:
        """
        Phase 6: Optional post-optimization path.

        When use_simple_flow_stream_maximization is False:
        - run grouped knapsack first to produce baseline
        - then run localized improvement search
        """
        # TODO: Implement local post-optimization
        return baseline_solution

    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
    # + Tests/test_FlowExpansionGatherCapturePlanConverter.py:
    # sanity-check that a materialized routed plan can pay every known capture
    # along its move list. Owned-city defenders are projected to grow by one
    # every two elapsed turns and undiscovered predicted cities keep their
    # contest reserve as a buffer; only captures inside the terminal all-fog
    # suffix (matching the converter fog allowance tiers) may stay speculative.
    def _routed_plan_is_affordable(self, plan: TilePlanInterface, asPlayer: int,
                                   target_path: tuple[Tile, ...]) -> bool:
        """Return False when the plan's own move order cannot fund a known capture.

        Fog tolerance comes only from flow_expansion_fog_allowance(target_path):
        an ordinary invisible capture inside that approved suffix may borrow a
        bounded cumulative deficit (post-capture army modeled as exactly 1),
        while visible tiles, intermediate fog captures, predicted cities, and
        zero-army owned moves are never tolerated.
        """
        moves = plan.get_move_list()

        def is_friendly_tile(t: Tile) -> bool:
            return t.player == asPlayer or (t.player >= 0 and self.map.team_ids_by_player_index[t.player] == self.team)

        allowance = flow_expansion_fog_allowance(target_path)
        fog_tiles = set(target_path[-(2 if allowance == 1 else 5):]) if allowance else set()
        remaining_allowance = allowance

        sim_army: dict[int, int] = {t.tile_index: self._get_tile_army(t) for t in plan.tileList}
        for idx, move in enumerate(moves):
            src = move.source
            dst = move.dest
            avail = sim_army.get(src.tile_index, 0)
            sent = max(0, (avail - 1) // 2 if move.move_half else avail - 1)
            if is_friendly_tile(dst):
                # A 1-army conduit leaf legitimately sends 0; it contributes
                # nothing but must not fail the plan — only captures are
                # affordability-gated.
                if sent > 0:
                    sim_army[dst.tile_index] = sent + sim_army.get(dst.tile_index, 0)
            else:
                defender = sim_army.get(dst.tile_index, self._get_tile_army(dst))
                if dst.isCity and dst.player >= 0:
                    defender += (idx + 1) // 2
                    if is_undiscovered_predicted_city(dst):
                        defender += get_predicted_city_army_reserve(dst)
                if sent <= defender:
                    # Only an ordinary invisible capture inside the approved
                    # terminal fog suffix may borrow bounded allowance; visible
                    # tiles, predicted cities, and anything else are rejected.
                    if (dst in fog_tiles and not dst.visible
                            and not is_undiscovered_predicted_city(dst)
                            and remaining_allowance > 0):
                        deficit = defender + 1 - sent
                        if deficit <= remaining_allowance:
                            remaining_allowance -= deficit
                            sim_army[dst.tile_index] = 1
                            sim_army[src.tile_index] = avail - sent
                            continue
                    return False
                sim_army[dst.tile_index] = sent - defender
            sim_army[src.tile_index] = avail - sent
        return True

    def _prune_routed_gather_schedule(
            self,
            plan: FlowExpansionCapturePlan,
            route: FlowExpansionCaptureRoute,
            asPlayer: int,
            base_plan: Gather.GatherCapturePlan,
            splits: list[FlowExpansionBorderSplit],
            main_budget: int,
            capture_tiles: set,
            expected_overkill: int,
            disjoint_targets: set,
    ) -> FlowExpansionCapturePlan:
        """Drop gather segments that only fed unreachable planned targets.

        Rebuilds the routed schedule (carrying the gather-path marking so only
        real donor chains are eligible), runs the bottom-up prune, then
        rebuilds the route keeping only retained-move signatures in
        capture_paths and re-stamps projected send sizes through the strict
        projection.  Any strict-projection failure keeps the unpruned legal
        plan rather than emitting an unfunded schedule; fog is never speculated
        into the prune budget.
        """
        army_at = self._get_tile_army
        gather_sched = FlowExpansionGatherSchedule(
            route.paths, route.ordered_moves, route.gather_indices)
        covered = {m.dest for m in route.ordered_moves} | set(disjoint_targets)
        missing_army = sum(army_at(t) + 1 for t in capture_tiles - covered)
        splits_overkill = sum(s.overkill for s in splits)
        allowance = max(0, expected_overkill + missing_army
                        - splits_overkill - route.overkill)

        # Strict projection with no branch-endpoint relaxation: legality is
        # the only gate a prune must satisfy, so side_ends stays empty.
        side_ends: set[Tile] = set()

        def is_affordable(candidate_moves: tuple) -> bool:
            return project_flow_expansion_moves_strict(
                list(candidate_moves), asPlayer, self.map, army_at,
                main_budget, side_ends) is not None

        pruned = prune_flow_expansion_gathers(
            gather_sched, asPlayer, missing_army, allowance, army_at,
            is_affordable)
        if len(pruned.moves) == len(gather_sched.moves):
            return plan

        retained = {(m.source.tile_index, m.dest.tile_index, m.move_half)
                    for m in pruned.moves}
        new_capture_paths = tuple(
            seg for seg in (
                tuple(m for m in path
                      if (m.source.tile_index, m.dest.tile_index,
                          m.move_half) in retained)
                for path in route.capture_paths)
            if seg)
        new_route = _dc_replace(
            route, capture_paths=new_capture_paths,
            ordered_moves=pruned.moves, paths=pruned.paths,
            gather_indices=None)
        # Stamp projected send sizes on the retained moves; if the strict
        # route cannot model the reduced (possibly fog-affected) schedule,
        # preserve the legal unpruned fallback instead of pruning.
        if project_flow_expansion_moves_strict(
                list(pruned.moves), asPlayer, self.map, army_at,
                main_budget, side_ends) is None:
            return plan
        return FlowExpansionCapturePlan(base_plan, new_route)

    def _explicit_disjoint_split_plan(
            self,
            split: FlowExpansionBorderSplit,
            base_plan: Gather.GatherCapturePlan,
            asPlayer: int,
            can_enter: typing.Callable[[Tile, Tile], bool],
            budget: int,
    ) -> FlowExpansionCapturePlan | None:
        """Wrap a disjoint split plan in an explicit segmented schedule.

        Routes the split's chain geometry through the gather scheduler and
        adopts it only when it reproduces the exact tile footprint within the
        split's own move count and passes strict projection; otherwise the
        already-exact compiled moves are wrapped into contiguous runs so the
        plan still reports truthful flow_paths without selecting new sends.
        """
        army_at = self._get_tile_army
        split_moves = base_plan.get_move_list()
        if not split_moves:
            return None
        chain = [split.root] + list(split.target)
        chain_geom = tuple(Move(a, b) for a, b in zip(chain, chain[1:]))
        donors = set(split.friendly_tiles) - {split.root}
        sched = order_flow_expansion_gathers(
            asPlayer, (chain_geom,), donors, set(), army_at, can_enter)
        base_tiles = {t for m in split_moves for t in (m.source, m.dest)}
        sched_tiles = {t for m in sched.moves for t in (m.source, m.dest)}
        adopted = None
        if (sched.moves and sched_tiles == base_tiles
                and len(sched.moves) <= len(split_moves)):
            if project_flow_expansion_moves_strict(
                    list(sched.moves), asPlayer, self.map, army_at,
                    max(len(sched.moves), len(split_moves)),
                    set()) is not None:
                adopted = sched
        if adopted is not None:
            ordered = tuple(adopted.moves)
            paths = adopted.paths
        else:
            ordered = tuple(split_moves)
            paths = _contiguous_move_runs(split_moves)
        route = FlowExpansionCaptureRoute(
            capture_paths=paths, ordered_moves=ordered,
            overkill=split.overkill, paths=paths)
        return FlowExpansionCapturePlan(base_plan, route)

    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
    # + Tests/test_FlowExpansionGatherCapturePlanConverter.py:
    # ordinary solo plans with a real capture and a physical island crossover
    # route through explicit choke-outward spines plus disjoint border splits so
    # the gather trunk feeds the choke before launching, instead of the
    # value-ordered capture MST which can take a friendly detour around it.
    # Returns None for shapes the converter does not own (pure staging, allied
    # transfer, or no physical crossover inside the selected sets) so the legacy
    # convert_contiguous path still handles them; converter bugs raise.
    def _try_materialize_routed_border_plans(
            self,
            border_pair: FlowBorderPairKey,
            gather_entry: FlowTurnsEntry,
            capture_entry: FlowTurnsEntry,
            enriched: EnrichedFlowTurnsEntry,
            gather_side_tiles: set,
            gathing: set,
            capping: set,
            target_side_pass_through: set,
            asPlayer: int,
    ) -> list[Gather.GatherCapturePlan] | None:
        """Build spine+split GatherCapturePlans for one border pair, or None."""
        # Tiles selected on both sides stay friendly (gather-side precedence),
        # so a crossable island tile that was already gathered is not remapped
        # into the target side.
        friendly_tiles = set(gather_side_tiles) | (set(gathing) - target_side_pass_through)
        # Allied hand-off shapes (any non-self tile on either side) keep the
        # legacy materialization path.
        if any(t.player != asPlayer for t in friendly_tiles | target_side_pass_through):
            return None
        if not gathing or not capping:
            return None
        target_side_tiles = (capping | target_side_pass_through) - friendly_tiles
        capture_tiles = set(capping)

        hard_negatives = self._get_hard_negative_tiles()
        if hard_negatives:
            excluded = set(hard_negatives)
            friendly_tiles -= excluded
            target_side_tiles -= excluded
            capture_tiles -= excluded
        if not friendly_tiles or not target_side_tiles or not capture_tiles:
            return None

        selected = friendly_tiles | target_side_tiles
        island_by_tile: dict[Tile, int] = {}
        for node in gather_entry.included_friendly_flow_nodes + capture_entry.included_target_flow_nodes:
            for tile in node.island.tile_set:
                if tile in selected:
                    island_by_tile[tile] = node.island.unique_id
        if self.island_builder is not None:
            # gather turns=0 seeds the friendly island from the island builder
            # rather than the flow nodes; register both border islands the same
            # way so membership-derived borders still resolve.
            for island_id in (border_pair.friendly_island_id, border_pair.target_island_id):
                island = self.island_builder.tile_islands_by_unique_id.get(island_id)
                if island is None:
                    continue
                for tile in island.tile_set:
                    if tile in selected:
                        island_by_tile.setdefault(tile, island.unique_id)

        army_at = self._get_tile_army
        safe_approaches_cache: dict[Tile, set] = {}

        def can_enter(src: Tile, dst: Tile) -> bool:
            if hard_negatives is not None and (src in hard_negatives or dst in hard_negatives):
                return False
            if is_undiscovered_predicted_city(dst):
                # Only the safe approach matters here; army may all be gathered
                # from upstream tiles, so affordability (which does charge the
                # reserve against accumulated army) is checked on the built plan.
                if dst not in safe_approaches_cache:
                    safe_approaches_cache[dst] = get_safe_predicted_city_approaches(self.map, dst)
                return src in safe_approaches_cache[dst]
            return True

        # Border membership comes from the selected islands first; only when no
        # allowed crossover pair results do we fall back to raw physical
        # adjacency inside the selected tile sets.
        friendly_border = {t for t in friendly_tiles if island_by_tile.get(t) == border_pair.friendly_island_id}
        target_border = {t for t in target_side_tiles if island_by_tile.get(t) == border_pair.target_island_id}
        with self.perf_timer.begin_move_event('FE phase5 find capture and gather spines'):
            spines = find_flow_expansion_spines(
                friendly_tiles, target_side_tiles, friendly_border, target_border,
                asPlayer, can_enter)
            if spines is None:
                friendly_border = {t for t in friendly_tiles if any(a in target_side_tiles for a in t.movable)}
                target_border = {t for t in target_side_tiles if any(a in friendly_tiles for a in t.movable)}
                if friendly_border and target_border:
                    spines = find_flow_expansion_spines(
                        friendly_tiles, target_side_tiles, friendly_border, target_border,
                        asPlayer, can_enter)
        if spines is None:
            return None

        expected_overkill = (self._get_effective_gathered_army_for_capture_entry(capture_entry, gather_entry)
                             - capture_entry.required_army)

        # Main-trunk builder shared by split viability checks and final
        # materialization; removing a split's donors can strand the trunk, so
        # the split solver asks this before committing to a split set. The
        # cache keys on consumed friendly tiles since only they change the
        # remaining attachment pool.
        main_plan_cache: dict[tuple[int, ...], Gather.GatherCapturePlan | None] = {}

        def build_main_plan(
                candidate_splits: list[FlowExpansionBorderSplit],
                reserved_friendly: frozenset[Tile] = frozenset(),
                require_affordable: bool = True,
        ) -> Gather.GatherCapturePlan | None:
            """Build the choke trunk plan with candidate split tiles removed.

            reserved_friendly tiles (friendly X already consumed by disjoint
            splits or the capture optimizer) are subtracted from the attach
            pool and folded into the cache key. require_affordable=False
            returns the rebuilt gather tree even when strict ordinary
            affordability fails, so the capture optimizer can re-price the
            same forest on its own projected schedule.
            Tests/test_FlowExpansionCaptureOptimizer.py::
            FlowExpansionCaptureOptimizerTests.test_half_split_survives_txtmap_round_trip
            """
            cache_key = tuple(sorted(
                {t.tile_index for s in candidate_splits for t in s.friendly_tiles}
                | {t.tile_index for t in reserved_friendly}))
            plan = main_plan_cache.get(cache_key, False)
            if plan is False:
                split_friendly: set = set()
                for split in candidate_splits:
                    split_friendly.update(split.friendly_tiles)
                remaining_friendly = (friendly_tiles - set(spines.friendly)
                                      - split_friendly - set(reserved_friendly))

                # Multi-source BFS seeded by the friendly spine choke-outwards plus
                # any initially owned target-spine pass-throughs; equal distance
                # prefers the choke-nearer trunk tile, then stable tile_index.
                # Split tiles and unselected tiles are never traversed.
                best_key: dict[Tile, tuple] = {}
                attach_parent: dict[Tile, Tile] = {}
                heap: list = []
                for i, t in enumerate(spines.friendly):
                    key = (0, i, t.tile_index)
                    best_key[t] = key
                    heapq.heappush(heap, (*key, t))
                for j, t in enumerate(t for t in spines.target if t.player == asPlayer):
                    key = (0, len(spines.friendly) + j, t.tile_index)
                    best_key[t] = key
                    heapq.heappush(heap, (*key, t))
                while heap:
                    dist, sidx, tidx, cur = heapq.heappop(heap)
                    if (dist, sidx, tidx) != best_key.get(cur):
                        continue
                    for nxt in cur.movable:
                        if nxt not in remaining_friendly or nxt in best_key:
                            continue
                        if not can_enter(nxt, cur):
                            continue
                        nkey = (dist + 1, sidx, nxt.tile_index)
                        best_key[nxt] = nkey
                        attach_parent[nxt] = cur
                        heapq.heappush(heap, (*nkey, nxt))

                # Main trunk: deepest friendly -> ... -> crossover -> target depth.
                trunk_seq = list(reversed(spines.friendly)) + list(spines.target)
                trunk_nodes: dict[Tile, GatherTreeNode] = {t: GatherTreeNode(t, None) for t in trunk_seq}
                for child, parent in zip(trunk_seq, trunk_seq[1:]):
                    trunk_nodes[child].toTile = parent
                    trunk_nodes[parent].children.append(trunk_nodes[child])
                trunk_root = trunk_nodes[trunk_seq[-1]]
                for t in sorted(remaining_friendly, key=lambda t: t.tile_index):
                    if t in attach_parent:
                        trunk_nodes[t] = GatherTreeNode(t, attach_parent[t])
                for t in sorted(remaining_friendly, key=lambda t: t.tile_index):
                    if t in trunk_nodes:
                        trunk_nodes[attach_parent[t]].children.append(trunk_nodes[t])

                plan = Gather.GatherCapturePlan.build_from_root_nodes(
                    self.map, [trunk_root], self._get_hard_negative_tiles(), asPlayer,
                    onlyCalculateFriendlyArmy=True)
                if not plan.get_move_list():
                    plan = None
                else:
                    plan._turns = len(plan.get_move_list())
                main_plan_cache[cache_key] = plan
            if plan is None:
                return None
            if require_affordable and not self._routed_plan_is_affordable(
                    plan, asPlayer, spines.target):
                return None
            return plan

        def main_is_viable(candidate_splits: list[FlowExpansionBorderSplit]) -> bool:
            """Split legality gate: trunk must build/afford AND stay in budget.

            The combined planned length (main moves plus each split's gather +
            capture moves) must fit the enriched turn budget before the solver
            may commit to a split set, so a pure stitching overflow can never
            silently drop every ordinary route after selection.
            """
            plan = build_main_plan(candidate_splits)
            if plan is None:
                return False
            return plan.length + sum(s.moves for s in candidate_splits) <= enriched.turns

        # Path search treats target-crossable friendly islands as traversable
        # target-side tiles; the split solver only spends real captures.
        with self.perf_timer.begin_move_event('FE phase5 search disjoint border splits'):
            splits = find_flow_expansion_border_splits(
                spines, friendly_tiles, capture_tiles, island_by_tile, army_at,
                expected_overkill, can_enter, selection_is_viable=main_is_viable)

        with self.perf_timer.begin_move_event('FE phase5 build main trunk plan'):
            main_plan = build_main_plan(splits)
        if main_plan is None:
            return None
        plans_out: list[Gather.GatherCapturePlan] = [main_plan]

        # Each accepted split becomes its own disjoint plan rooted at its
        # declared donor; solver-guaranteed splits are never silently dropped.
        for split in splits:
            nodes: dict[Tile, GatherTreeNode] = {
                t: GatherTreeNode(t, None) for t in set(split.friendly_tiles) | set(split.target)}
            for s, p in split.gather_edges:
                nodes[s].toTile = p
                nodes[p].children.append(nodes[s])
            chain = [split.root] + list(split.target)
            for child, parent in zip(chain, chain[1:]):
                nodes[child].toTile = parent
                nodes[parent].children.append(nodes[child])
            split_plan = Gather.GatherCapturePlan.build_from_root_nodes(
                self.map, [nodes[chain[-1]]], self._get_hard_negative_tiles(), asPlayer,
                onlyCalculateFriendlyArmy=True)
            split_moves = split_plan.get_move_list()
            if not split_moves:
                raise AssertionError(
                    f'selected border split produced no moves: '
                    f'root=({split.root.x},{split.root.y}) '
                    f'target={[(t.x, t.y) for t in split.target]}')
            split_plan._turns = len(split_moves)
            plans_out.append(split_plan)

        # The viable callback already enforced this budget during selection;
        # reaching here over budget means the invariant broke, so fail loudly
        # rather than silently emitting an over-budget plan set.
        if sum(plan._turns for plan in plans_out) > enriched.turns:
            raise AssertionError(
                f'routed border plans exceed enriched turn budget '
                f'{enriched.turns}: '
                f'{[(p._turns, sorted((t.x, t.y) for t in p.tileSet)) for p in plans_out]}')

        # Capture-side route optimization: search the materialized trunk for
        # validated reconnect/split restructures through unused selected
        # tiles. Only a strictly-valid improved schedule replaces the main
        # plan; any failure keeps the baseline untouched (including its fog
        # allowance). No new choice path or priority is introduced - the
        # optimized plan competes in the same knapsack slot.
        # Tests/test_FlowExpansionCaptureOptimizer.py::
        # FlowExpansionCaptureOptimizerTests.test_half_split_survives_txtmap_round_trip
        trunk = tuple(reversed(spines.friendly)) + tuple(spines.target)
        first_eligible = len(spines.friendly) - 1
        window = _window_island_ids(spines.friendly, island_by_tile)
        while first_eligible > 0 and island_by_tile.get(trunk[first_eligible - 1]) in window:
            first_eligible -= 1
        split_friendly = {t for s in splits for t in s.friendly_tiles}
        split_targets = {t for s in splits for t in s.target}
        friend_x = {t for t in friendly_tiles - set(trunk) - split_friendly
                    if island_by_tile.get(t) in window}
        target_x = target_side_tiles - set(trunk) - split_targets
        orphan_seeds, orphan_reachable = _orphan_baseline(
            friendly_tiles - set(trunk), set(trunk))
        remaining_quota = (max(0, expected_overkill)
                           + flow_expansion_fog_allowance(spines.target)
                           - sum(s.overkill for s in splits)
                           - _orphan_cost(friendly_tiles - set(trunk), split_friendly,
                                          orphan_seeds, orphan_reachable, army_at))

        # True main-plan budget: the enriched turn budget minus whatever the
        # disjoint split plans already spend.
        main_budget = enriched.turns - sum(p.length for p in plans_out[1:])

        # Gather-side router: order_flow_expansion_gathers turns each tentative
        # capture geometry into a full executable schedule - ordinary owned
        # donors run before launch while crossing donors are inserted just
        # before their anchor's first departure.  Donors are the friendly-side
        # owned tiles minus disjoint-split consumers; crossing_friendly is the
        # owned target-side crossing set whose island contributes an owned
        # tile to this candidate's geometry.  Geometry tiles are excluded from
        # the donor pool inside the router itself.
        def schedule_for(
                geom: tuple[tuple[Move, ...], ...],
        ) -> FlowExpansionGatherSchedule:
            geom_tiles = {t for seg in geom for m in seg
                          for t in (m.source, m.dest)}
            owned_geom_islands = {
                island_by_tile[t] for t in geom_tiles
                if t.player == asPlayer and t in island_by_tile}
            crossing = {
                t for t in target_side_tiles
                if t.player == asPlayer
                and island_by_tile.get(t) in owned_geom_islands}
            return order_flow_expansion_gathers(
                asPlayer, geom, friendly_tiles - split_friendly, crossing,
                army_at, can_enter)

        # Baseline eligibility: the optimizer only runs when the unused target
        # side still holds at least one real hostile capture (neutral or
        # non-teammate enemy; friendly pass-throughs do not qualify).
        our_team = self.map.team_ids_by_player_index[asPlayer]
        route: FlowExpansionCaptureRoute | None = None
        if any(t.player == -1
               or (t.player >= 0
                   and self.map.team_ids_by_player_index[t.player] != our_team)
               for t in target_x):
            with self.perf_timer.begin_move_event('FE phase5 optimize capture route (includes gather scheduling)'):
                route = optimize_flow_expansion_capture(
                    self.map, asPlayer, trunk, first_eligible, friend_x, target_x,
                    # The legacy per-anchor gather callback is superseded by
                    # schedule_for, which owns the whole executable schedule; the
                    # old direct-optimizer API still requires a callable, so pass
                    # an empty reservation map (never consulted when schedule_for
                    # is present).
                    lambda _reserved: {},
                    army_at, can_enter,
                    main_budget,
                    max(0, remaining_quota),
                    # Orphan donors cover every friendly tile this plan relies
                    # on - including gather-side tiles outside the BFS window
                    # and originally-owned target pass-throughs - so a detour
                    # that strands their army is charged against the shared
                    # overkill budget. They join reachability only, never the
                    # candidate pool.
                    orphan_friendly=((friendly_tiles | {
                        t for t in target_x if t.player == asPlayer})
                        - set(trunk) - split_friendly),
                    schedule_for=schedule_for)

        # Every ordinary real crossover plan emits an explicit segmented
        # schedule (gather + capture) carrying real flow_paths, whether or not
        # the capture optimizer found an improvement and whether or not the
        # unused target side still holds a hostile tile.
        prefix_tiles = trunk[:first_eligible + 1]
        main_tiles = trunk[first_eligible:]
        explicit_plan: FlowExpansionCapturePlan | None = None
        prune_ok = False
        active_route: FlowExpansionCaptureRoute | None = None
        if len(main_tiles) >= 2:
            if route is not None:
                # The optimizer already validated this exact schedule through
                # _validate_schedule on every candidate including the accepted
                # one, so it is safe to emit directly.
                active_route = route
                explicit_plan = FlowExpansionCapturePlan(main_plan, route)
                prune_ok = True
            else:
                # No capture-side improvement: route the baseline spine
                # geometry through the gather scheduler so the plan still
                # carries an exact executable order rather than the
                # approximate gather forest. capture_paths keeps the existing
                # capture slice (the post-prefix trunk thread), matching the
                # optimizer's own segment convention.
                base_geom = (
                    tuple(Move(a, b) for a, b in zip(prefix_tiles, prefix_tiles[1:])),
                    tuple(Move(a, b) for a, b in zip(main_tiles, main_tiles[1:])),
                )
                with self.perf_timer.begin_move_event('FE phase5 schedule baseline gathers'):
                    base_sched = schedule_for(base_geom)
                if len(base_sched.moves) <= main_budget:
                    fallback_route = FlowExpansionCaptureRoute(
                        capture_paths=(tuple(Move(a, b) for a, b in
                                             zip(main_tiles, main_tiles[1:])),),
                        ordered_moves=base_sched.moves,
                        overkill=0,
                        paths=base_sched.paths,
                        gather_indices=base_sched.gather_indices)
                    fallback = FlowExpansionCapturePlan(main_plan, fallback_route)
                    # Never emit an illegal plan: adopt the explicit schedule
                    # only when its exact order still funds every known
                    # capture under the fog allowance; otherwise fall through
                    # to the validated baseline wrap below.
                    if self._routed_plan_is_affordable(fallback, asPlayer, spines.target):
                        active_route = fallback_route
                        explicit_plan = fallback
                        prune_ok = True
                if explicit_plan is None:
                    # The new schedule failed strict/fog/budget validation:
                    # wrap the previous validated exact baseline move order
                    # with paths split into actual contiguous runs so the plan
                    # still reports truthful flow_paths without selecting any
                    # new sends.
                    baseline_moves = main_plan.get_move_list()
                    baseline_paths = _contiguous_move_runs(baseline_moves)
                    active_route = FlowExpansionCaptureRoute(
                        capture_paths=baseline_paths,
                        ordered_moves=tuple(baseline_moves),
                        overkill=0,
                        paths=baseline_paths)
                    explicit_plan = FlowExpansionCapturePlan(main_plan, active_route)
            if prune_ok and active_route is not None:
                with self.perf_timer.begin_move_event('FE phase5 prune and revalidate gathers'):
                    explicit_plan = self._prune_routed_gather_schedule(
                        explicit_plan, active_route, asPlayer,
                        main_plan, splits, main_budget, capture_tiles,
                        expected_overkill, split_targets)
            # Explicit routed plans report exact coverage only; drop the
            # flow-estimated approximate captures the base plan carried so
            # unused targets are never claimed.
            explicit_plan.approximate_capture_tiles = set()
            plans_out[0] = explicit_plan

        # Disjoint split plans also carry explicit segmented schedules: the
        # gather router is adopted only when it reproduces the exact footprint
        # within budget, otherwise their already-exact compiled moves are
        # wrapped into contiguous runs.
        if splits:
            with self.perf_timer.begin_move_event('FE phase5 schedule disjoint split gathers'):
                for idx, split in enumerate(splits):
                    if idx + 1 < len(plans_out):
                        explicit_split = self._explicit_disjoint_split_plan(
                            split, plans_out[idx + 1], asPlayer, can_enter, main_budget)
                        if explicit_split is not None:
                            plans_out[idx + 1] = explicit_split

        # Econ: base+priority weight per actual covered target, residual
        # (city premium) preserved only over retained enemy cities.
        weights: dict[Tile, float] = {}
        for t in capping:
            weight = 1.0
            if t.player >= 0 and self.map.team_ids_by_player_index[t.player] == self.target_team:
                weight = ITERATIVE_EXPANSION_EN_CAP_VAL
            if self.bonus_capture_point_matrix is not None:
                weight += self.bonus_capture_point_matrix.raw[t.tile_index]
            weights[t] = weight
        residual = capture_entry.econ_value - sum(weights.values())
        bonus_targets = {t for t in capping if t.isCity and t.player >= 0} or set(capping)
        for plan in plans_out:
            covered = set(plan.tileSet) & capping
            econ = sum(weights[t] for t in covered)
            if bonus_targets:
                econ += residual * len(covered & bonus_targets) / len(bonus_targets)
            plan.econValue = econ
            friendly_sources = [t for t in plan.tileSet if t.player == asPlayer]
            plan.gathered_army = sum(max(0, self._get_tile_army(t) - 1) for t in friendly_sources)
        return plans_out

    def _materialize_plans(
        self,
        solution: dict,
    ) -> list[TilePlanInterface]:
        """
        Phase 5: Convert chosen lookup entries into GatherCapturePlan objects.

        Responsibilities:
        - reconstruct chosen gather/capture island sets
        - derive concrete tile paths / moves
        - populate plan metrics consistently with old tests
        - include selected external options (intercepts, etc.) in the output
        """
        if not solution:
            return []

        plans = []
        asPlayer = self.friendlyGeneral.player
        plan_errors: list[tuple] = []  # Collect all errors for aggregated reporting

        # Track which external options were selected
        selected_external_ids: set[str] = set()

        for key, item in solution.items():
            # Handle external options (intercepts, etc.)
            if isinstance(item, ExternalPlanOption):
                selected_external_ids.add(key)
                # External options are already TilePlanInterface (e.g., InterceptionOptionInfo)
                # Return them directly without materialization
                plans.append(item.plan)
                if self.log_debug and SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK:
                    logbook.warning(
                        f"FE_DIAG_MATERIALIZE_EXTERNAL key={key} type={type(item.plan).__name__} "
                        f"turns={item.turns} econ={item.econ_value:.2f} "
                        f"density={item.econ_value / max(item.turns, 1):.3f} "
                        f"tiles={sorted((t.x, t.y) for t in item.tile_set)} plan={item.plan}"
                    )
                if self.log_debug:
                    logbook.info(f"_materialize_plans: including external option {type(item.plan).__name__} "
                                 f"turns={item.turns} value={item.econ_value:.2f}")
                continue

            # Handle flow-based entries
            enriched: EnrichedFlowTurnsEntry = item
            border_pair = key
            capture_entry = enriched.capture_entry
            gather_entry = enriched.gather_entry

            # Reconstruct gather tile set from included friendly flow nodes.
            # When gather.turns==0 (no upstream gather needed), seed from the border pair's
            # own friendly island so we always have at least one root tile.
            # If the gather entry marks an incomplete island (only some of its tiles were
            # planned), restrict that island to just the planned tile count so that
            # plan._turns = len(gathing) + len(capping) - 1 matches turns.
            #
            # For partial gathers, we must select tiles closest to the capture border
            # (not by army value) to maintain physical connectivity with capture tiles.
            gathing: set = set()

            # First pass: collect all full islands and determine border adjacency
            # for partial island tile selection
            capture_island_ids = {n.island.unique_id for n in capture_entry.included_target_flow_nodes}
            # Also get IDs of other friendly islands in the gather chain for connectivity
            friendly_island_ids = {n.island.unique_id for n in gather_entry.included_friendly_flow_nodes}

            if self.log_debug and SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK:
                logbook.info(f'[GATHER_DEBUG] border_pair {border_pair.friendly_island_id}->{border_pair.target_island_id}')
                logbook.info(f'  friendly_flow_nodes: {[n.island.unique_id for n in gather_entry.included_friendly_flow_nodes]}')
                logbook.info(f'  incomplete_friendly_island_id: {gather_entry.incomplete_friendly_island_id}')
                logbook.info(f'  incomplete_friendly_tile_count: {gather_entry.incomplete_friendly_tile_count}')

            for flow_node in gather_entry.included_friendly_flow_nodes:
                island = flow_node.island
                gatherable_island_tiles = island.tile_set
                if island.team == self.team and any(tile.player != asPlayer for tile in island.tile_set):
                    gatherable_island_tiles = {tile for tile in island.tile_set if not tile.isGeneral}
                if (gather_entry.incomplete_friendly_island_id is not None and
                        island.unique_id == gather_entry.incomplete_friendly_island_id):
                    tiles_to_gather = island.tile_count - gather_entry.incomplete_friendly_tile_count
                    if tiles_to_gather <= 0:
                        continue
                    # For partial gather, select tiles closest to capture islands
                    # AND tiles adjacent to other friendly islands in the chain
                    # to maintain physical connectivity
                    partial_gather_tiles = self._select_partial_gather_tiles(
                        island, capture_island_ids, tiles_to_gather,
                        other_friendly_island_ids=friendly_island_ids - {island.unique_id},
                        connected_tiles=gathing
                    )
                    if self.log_debug:
                        logbook.info(f'  island {island.unique_id}: partial gather {len(partial_gather_tiles)}/{island.tile_count} tiles: {sorted([(t.x, t.y) for t in partial_gather_tiles])}')
                    gathing.update(tile for tile in partial_gather_tiles if tile in gatherable_island_tiles)
                else:
                    if self.log_debug and SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK:
                        logbook.info(f'  island {island.unique_id}: full gather {len(gatherable_island_tiles)} tiles')
                    gathing.update(gatherable_island_tiles)
            if not gathing and self.island_builder is not None:
                fr_island = self.island_builder.tile_islands_by_unique_id.get(border_pair.friendly_island_id)
                if fr_island is not None:
                    gathing.update(fr_island.tile_set)
            if gathing:
                connected_gathing = self._connect_allied_gather_components_to_owned_tiles(gathing, asPlayer)
                if not connected_gathing:
                    continue
                gathing = connected_gathing

            # Snapshot the pure gather side before target-crossable pass-through
            # tiles are merged in below; the routed converter needs the original
            # ownership so overlap tiles keep their gather-side classification.
            gather_side_tiles = set(gathing)

            # Reconstruct capture tile set from included target flow nodes.
            # Target-crossable friendly islands (team == self.team) on the capture path
            # are pass-through gather nodes, not captures — include them in gathing.
            capping: set = set()
            target_side_pass_through: set = set()
            for flow_node in capture_entry.included_target_flow_nodes:
                island = flow_node.island
                if island.team == self.team:
                    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
                    # + Tests/test_FlowExpansionGatherCapturePlanConverter.py:
                    # a partially-selected crossable island must use the same
                    # explicit capture budget as regular target islands rather
                    # than sweeping its whole tile set into the pass-through.
                    if (capture_entry.incomplete_target_island_id is not None and
                            island.unique_id == capture_entry.incomplete_target_island_id):
                        tiles_to_capture = island.tile_count - capture_entry.incomplete_target_tile_count
                        if tiles_to_capture <= 0:
                            continue
                        pass_through = {
                            tile for tile in self._select_partial_capture_tiles(
                                island, gathing | capping | target_side_pass_through, tiles_to_capture)
                            if not tile.isGeneral}
                    else:
                        pass_through = {tile for tile in island.tile_set if not tile.isGeneral}
                    gathing.update(pass_through)
                    target_side_pass_through.update(pass_through)
                    continue

                # Check if this island has partial capture (incomplete capture)
                if (capture_entry.incomplete_target_island_id is not None and
                        island.unique_id == capture_entry.incomplete_target_island_id):
                    # Calculate how many tiles to capture from this island
                    # incomplete_target_tile_count = tiles NOT captured
                    tiles_to_capture = island.tile_count - capture_entry.incomplete_target_tile_count
                    if tiles_to_capture <= 0:
                        continue  # Skip this island entirely

                    # Select tiles closest to friendly territory (the border)
                    # Build a distance map from friendly tiles (gathered or border)
                    partial_capture_tiles = self._select_partial_capture_tiles(
                        island, gathing | capping, tiles_to_capture
                    )
                    capping.update(partial_capture_tiles)
                else:
                    capping.update(island.tile_set)

            # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
            # The capture lookup table gates speculative fog-predicted cities
            # against an army-ordered prefix, but partial-capture materialization
            # re-selects tiles by connectivity (_select_partial_capture_tiles),
            # which can include a predicted city the ordered prefix never
            # reached. Re-validate every speculative city in the concrete
            # capping set against the actual gathered/captured prefix here so
            # the buffer cannot be bypassed by tile reordering.
            unsafe_predicted_city: Tile | None = None
            for cap_tile in capping:
                if not is_undiscovered_predicted_city(cap_tile):
                    continue
                safe_approaches = get_safe_predicted_city_approaches(self.map, cap_tile)
                viable_approaches = set(cap_tile.movable) & safe_approaches & (gathing | capping)
                if len(viable_approaches) == 0:
                    unsafe_predicted_city = cap_tile
                    break
            if unsafe_predicted_city is not None:
                logbook.info(
                    f"FE_PREDICTED_CITY_REJECT turn={self.map.turn} city={unsafe_predicted_city.x},{unsafe_predicted_city.y} "
                    f"reason=no_safe_materialized_approach reserve={PREDICTED_CITY_ARMY_RESERVE} "
                    f"borderPair={border_pair.friendly_island_id}->{border_pair.target_island_id}")
                continue

            if gathing:
                connected_gathing = self._connect_allied_gather_components_to_owned_tiles(gathing, asPlayer)
                if not connected_gathing:
                    continue
                gathing = connected_gathing

            if not gathing and not capping:
                raise Exception(f'SHOULD NOT BE REACHABLE - NOT GATHING AND NOT CAPPING? WAS _materialize_plans: skipping border pair {border_pair.friendly_island_id}->{border_pair.target_island_id} (no tiles)')
                if self.log_debug:
                    logbook.info(f'_materialize_plans: skipping border pair {border_pair.friendly_island_id}->{border_pair.target_island_id} (no tiles)')
                continue

            # # Derive border root tiles: friendly tiles physically adjacent to capture tiles
            # all_border_tiles: set = set()
            # if gathing and capping:
            #     for t in capping:
            #         for adj in t.movable:
            #             if adj in gathing:
            #                 all_border_tiles.add(adj)
            #
            # root_tiles = all_border_tiles if all_border_tiles else gathing

            genDistsRaw = self.island_builder.intergeneral_analysis.aMap.raw
            # derive furthest capping tiles:
            all_furthest_tiles = set()
            if gathing and capping:
                for t in capping:
                    isFurthest = True
                    for adj in t.movable:
                        if adj in capping and genDistsRaw[t.tile_index] < genDistsRaw[adj.tile_index]:
                            isFurthest = False
                            break
                    if isFurthest:
                        all_furthest_tiles.add(t)

            root_tiles = all_furthest_tiles if all_furthest_tiles else gathing

            if self.log_debug and SHOULD_LOG_PLAN_MATERIALIZATION_POST_KNAPSACK:
                logbook.info(
                    f'_materialize_plans: {border_pair.friendly_island_id}->{border_pair.target_island_id} '
                    # f'gathing={len(gathing)} capping={len(capping)} border_tiles={len(all_border_tiles)}'
                    f'gathing={len(gathing)} capping={len(capping)} furthest_tiles={len(all_furthest_tiles)}'
                )
                logbook.info(
                    f'  gather_entry.turns={gather_entry.turns} '
                    f'gather_entry.included_friendly_flow_nodes count={len(gather_entry.included_friendly_flow_nodes)} '
                    f'islands=[{", ".join(str(n.island.unique_id) for n in gather_entry.included_friendly_flow_nodes)}]'
                )
                logbook.info(
                    f'  capture_entry.turns={capture_entry.turns} '
                    f'capture_entry.included_target_flow_nodes count={len(capture_entry.included_target_flow_nodes)} '
                    f'islands=[{", ".join(str(n.island.unique_id) for n in capture_entry.included_target_flow_nodes)}]'
                )
                logbook.info(f'  gathing tiles: {" | ".join(f"{t.x},{t.y}" for t in sorted(gathing, key=lambda t: (t.x, t.y)))}')
                logbook.info(f'  capping tiles: {" | ".join(f"{t.x},{t.y}" for t in sorted(capping, key=lambda t: (t.x, t.y)))}')
                logbook.info(f'  root_tiles: {" | ".join(f"{t.x},{t.y}" for t in sorted(root_tiles, key=lambda t: (t.x, t.y)))}')

            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
            # + Tests/test_FlowExpansionGatherCapturePlanConverter.py:
            # ordinary solo plans with a real capture and a physical island
            # crossover route through explicit choke-outward spines plus disjoint
            # border splits instead of the value-ordered capture MST, which can
            # take a friendly detour around the gather trunk.
            routed_plans = self._try_materialize_routed_border_plans(
                border_pair, gather_entry, capture_entry, enriched,
                gather_side_tiles, gathing, capping, target_side_pass_through, asPlayer)
            if routed_plans is not None:
                plans.extend(routed_plans)
                continue

            try:
                plan = Gather.convert_contiguous_capture_tiles_to_gather_capture_plan(
                    self.map,
                    rootTiles=root_tiles,
                    tiles=gathing,
                    negativeTiles=self._get_hard_negative_tiles(),
                    searchingPlayer=asPlayer,
                    priorityMatrix=None,
                    useTrueValueGathered=False,
                    captures=capping,
                    intergeneral_analysis=self.island_builder.intergeneral_analysis,
                )
                plan._turns = enriched.turns
                plan.econValue = capture_entry.econ_value
                if self.log_debug and self._is_diag_border_pair(border_pair):
                    first_move = plan.get_first_move() if plan.get_move_list() else None
                    logbook.warning(
                        f"FE_DIAG_MATERIALIZED {border_pair.friendly_island_id}->{border_pair.target_island_id}: "
                        f"econ={plan.econValue:.2f} turns={plan.length} "
                        f"gathing={sorted((t.x, t.y) for t in gathing)} "
                        f"capping={sorted((t.x, t.y) for t in capping)} "
                        f"rootTiles={sorted((t.x, t.y) for t in root_tiles)} "
                        f"firstMove={first_move}"
                    )
            except Exception as ex:
                # Collect error for aggregated reporting
                error_details = {
                    'border_pair': f"{border_pair.friendly_island_id}->{border_pair.target_island_id}",
                    'gathing_count': len(gathing),
                    'capping_count': len(capping),
                    'root_tiles_count': len(root_tiles),
                    'gather_entry_turns': gather_entry.turns,
                    'capture_entry_turns': capture_entry.turns,
                    'exception': str(ex),
                    'exception_type': type(ex).__name__,
                }
                plan_errors.append((border_pair, error_details, ex))
                if self.log_debug:
                    logbook.info(f'_materialize_plans: skipping border pair {border_pair.friendly_island_id}->{border_pair.target_island_id} (plan build failed): {ex}')
                continue

            plans.append(plan)

        # Aggregate error reporting: log all failures together for visibility
        if plan_errors:
            error_summary = [
                f"\n{'='*80}",
                f"FLOW_EXPANSION_V2: PLAN MATERIALIZATION ERRORS",
                f"{'='*80}",
                f"Total plans attempted: {len(solution)}",
                f"Successful plans: {len(plans)}",
                f"Failed plans: {len(plan_errors)}",
                f"\nFAILED BORDER PAIRS:",
            ]
            for i, (border_pair, details, ex) in enumerate(plan_errors, 1):
                error_summary.append(
                    f"  {i}. {details['border_pair']}: {details['exception_type']}: {details['exception']}"
                )
                error_summary.append(
                    f"     (gathing={details['gathing_count']}, capping={details['capping_count']}, "
                    f"gather_turns={details['gather_entry_turns']}, capture_turns={details['capture_entry_turns']})"
                )
            error_summary.append(f"{'='*80}\n")
            logbook.error("\n".join(error_summary))

            fatal_plan_errors = [
                (border_pair, details, ex)
                for border_pair, details, ex in plan_errors
                if "GATHER_CAPTURE_PLAN_NO_MOVE_ERROR" not in details['exception']
            ]

            # DONT EVER FUCKING EVER EVER EVER IGNORE ERRORS. WE WANT CORRECT BEHAVIOR, FAILURES ARE HERE TO FIND THE BUGS, NOT BE SILENTLY FUCKING IGNORED.
            if len(plan_errors) > 0:
                all_errors_str = "\n\n".join([
                    f"{details['border_pair']}: {details['exception_type']}: {details['exception']}"
                    for _, details, _ in fatal_plan_errors
                ])
                raise AssertionError(
                    f"ALL {len(fatal_plan_errors)} plan materializations failed!\n\n"
                    f"Errors:\n{all_errors_str}\n\n"
                    f"Check logs above for detailed parameter dumps from each failed GCP creation."
                )

        return plans

    def _find_owned_entry_path_for_allied_gather(self, gather_tiles: set, as_player: int) -> set:
        if not gather_tiles:
            return set()

        queue = deque()
        visited: set = set()
        parent_by_tile = {}
        for tile in gather_tiles:
            queue.append(tile)
            visited.add(tile)
            parent_by_tile[tile] = None

        while queue:
            tile = queue.popleft()
            if tile.player == as_player:
                path = set()
                cur = tile
                while cur is not None:
                    path.add(cur)
                    cur = parent_by_tile[cur]
                return path

            for adj in tile.movable:
                if adj in visited:
                    continue
                if adj.player < 0 or self.map.team_ids_by_player_index[adj.player] != self.team:
                    continue
                if adj.player != as_player and adj.isGeneral:
                    continue
                visited.add(adj)
                parent_by_tile[adj] = tile
                queue.append(adj)

        return set()

    def _connect_allied_gather_components_to_owned_tiles(self, gather_tiles: set, as_player: int) -> set:
        if not gather_tiles:
            return set()

        remaining = set(gather_tiles)
        connected_tiles = set(gather_tiles)
        while remaining:
            component = set()
            queue = deque([remaining.pop()])
            while queue:
                tile = queue.popleft()
                component.add(tile)
                for adj in tile.movable:
                    if adj in remaining:
                        remaining.remove(adj)
                        queue.append(adj)

            if any(tile.player == as_player for tile in component):
                continue

            entry_path = self._find_owned_entry_path_for_allied_gather(component, as_player)
            if not entry_path:
                return set()
            connected_tiles.update(entry_path)

        return connected_tiles

    def _select_partial_capture_tiles(
        self,
        island,
        friendly_tiles: set,
        tiles_to_capture: int
    ) -> set:
        """
        Select a subset of tiles from an island for partial capture.

        Strategy:
        1. Build a distance map from friendly tiles (border/gathered tiles)
        2. Sort island tiles by distance to friendly tiles (closest first)
        3. Select tiles_to_capture closest tiles, prioritizing path connectivity

        This ensures we capture tiles on the path from the border, not random
        tiles deep in the island interior.

        Args:
            island: The island being partially captured
            friendly_tiles: Set of friendly tiles (border/gathered) adjacent to this island
            tiles_to_capture: Number of tiles to select from this island

        Returns:
            Set of tiles to include in the capture plan
        """
        if tiles_to_capture >= island.tile_count:
            return set(island.tile_set)

        if tiles_to_capture <= 0:
            return set()

        # Find tiles in the island that are adjacent to friendly tiles
        # These form the "entry points" into the island
        entry_points = set()
        for tile in island.tile_set:
            for neighbor in tile.movable:
                if neighbor in friendly_tiles:
                    entry_points.add(tile)
                    break

        if not entry_points:
            # No direct adjacency - use tiles closest to any friendly tile
            entry_points = set(island.tile_set)

        # Build a connected component from one entry point within the island
        # using BFS to find the shortest path through the island
        queue = deque()
        distances = {}
        selected = set()

        entry = min(entry_points, key=lambda t: (t.x, t.y))
        queue.append((entry, 0))
        distances[entry] = 0
        if self.log_debug:
            logbook.warning(
                f"FE_DIAG_ORDER_PARTIAL_CAPTURE_START island={self._diag_island_summary(island)} "
                f"tilesToCapture={tiles_to_capture} friendlyTiles={sorted((t.x, t.y) for t in friendly_tiles)} "
                f"entryPoints={sorted((t.x, t.y) for t in entry_points)} chosenEntry={(entry.x, entry.y)}"
            )

        while queue and len(selected) < tiles_to_capture:
            tile, dist = queue.popleft()
            selected.add(tile)
            if self.log_debug:
                logbook.warning(
                    f"FE_DIAG_ORDER_PARTIAL_CAPTURE_POP island={island.unique_id} "
                    f"tile={(tile.x, tile.y)} dist={dist} selected={sorted((t.x, t.y) for t in selected)} "
                    f"queued={[(t.x, t.y, d) for t, d in queue]}"
                )
            for neighbor in tile.movable:
                if neighbor in island.tile_set and neighbor not in distances:
                    distances[neighbor] = dist + 1
                    queue.append((neighbor, dist + 1))
                    if self.log_debug:
                        logbook.warning(
                            f"FE_DIAG_ORDER_PARTIAL_CAPTURE_ENQUEUE island={island.unique_id} "
                            f"from={(tile.x, tile.y)} neighbor={(neighbor.x, neighbor.y)} dist={dist + 1}"
                        )

        if self.log_debug:
            logbook.info(
                f'_select_partial_capture_tiles: island {island.unique_id} '
                f'(tiles={island.tile_count}) -> capturing {len(selected)} tiles: '
                f'{" | ".join(f"{t.x},{t.y}" for t in sorted(selected, key=lambda t: (t.x, t.y)))}'
            )

        return selected

    def _select_partial_gather_tiles(
            self,
            island: 'TileIsland',
            capture_island_ids: set[int],
            tiles_to_gather: int,
            other_friendly_island_ids: set[int] | None = None,
            connected_tiles: set['Tile'] | None = None
    ) -> set:
        """
        Select a subset of tiles from a gather island for partial gather.

        Strategy:
        1. Find tiles in the island that are adjacent to capture islands
           (these are the "exit points" toward the capture)
        2. ALSO find tiles adjacent to other friendly islands in the chain
           (to maintain connectivity through the gather path)
        3. Build distance map from exit points within the island using BFS
        4. Select tiles_to_gather closest tiles, prioritizing path connectivity

        This ensures we gather tiles on the path to the capture border,
        not random tiles deep in the island interior that would be disconnected.

        Args:
            island: The friendly island being partially gathered
            capture_island_ids: Set of island unique_ids that are capture targets
            tiles_to_gather: Number of tiles to select from this island
            other_friendly_island_ids: Set of other friendly island IDs in the gather chain

        Returns:
            Set of tiles to include in the gather plan
        """
        if tiles_to_gather >= island.tile_count:
            return set(island.tile_set)

        if tiles_to_gather <= 0:
            return set()

        # Find tiles in the island that are adjacent to capture islands
        # These form the "exit points" toward the capture
        connected_exit_points = set()
        exit_points = set()
        for tile in island.tile_set:
            for neighbor in tile.movable:
                neighbor_island = self.island_builder.tile_island_lookup.raw[neighbor.tile_index]
                if neighbor_island is not None:
                    if connected_tiles is not None and neighbor in connected_tiles:
                        connected_exit_points.add(tile)
                        break
                    # Check if neighbor is a capture island
                    if neighbor_island.unique_id in capture_island_ids:
                        exit_points.add(tile)
                        break
                    # ALSO check if neighbor is another friendly island in the chain
                    if (other_friendly_island_ids is not None and
                            neighbor_island.unique_id in other_friendly_island_ids):
                        exit_points.add(tile)
                        break

        if connected_exit_points:
            exit_points = connected_exit_points

        if not exit_points:
            logbook.info(f'NO DIRECT ADJACENCY TO CAPTURE...? {island}')
            # No direct adjacency to capture - use tiles closest to island border
            # (tiles that have neighbors outside this island)
            for tile in island.tile_set:
                for neighbor in tile.movable:
                    neighbor_island = self.island_builder.tile_island_lookup.get(neighbor)
                    if neighbor_island is None or neighbor_island.unique_id != island.unique_id:
                        exit_points.add(tile)
                        break

        if not exit_points:
            raise AssertionError(f'NO exit_points...? {island}')
            # Fallback: use all tiles as entry points
            exit_points = set(island.tile_set)

        # Build distance map from exit points within the island
        # using BFS to find the shortest path through the island
        queue = deque()
        distances = {}
        selected = set()

        exit_tile = min(exit_points, key=lambda t: (t.x, t.y))
        queue.append((exit_tile, 0))
        distances[exit_tile] = 0
        if self.log_debug:
            logbook.warning(
                f"FE_DIAG_ORDER_PARTIAL_GATHER_START island={self._diag_island_summary(island)} "
                f"tilesToGather={tiles_to_gather} captureIds={sorted(capture_island_ids)} "
                f"otherFriendlyIds={sorted(other_friendly_island_ids) if other_friendly_island_ids is not None else None} "
                f"connectedTiles={sorted((t.x, t.y) for t in connected_tiles) if connected_tiles is not None else None} "
                f"exitPoints={sorted((t.x, t.y) for t in exit_points)} chosenExit={(exit_tile.x, exit_tile.y)}"
            )

        while queue and len(selected) < tiles_to_gather:
            tile, dist = queue.popleft()
            selected.add(tile)
            if self.log_debug:
                logbook.warning(
                    f"FE_DIAG_ORDER_PARTIAL_GATHER_POP island={island.unique_id} "
                    f"tile={(tile.x, tile.y)} dist={dist} selected={sorted((t.x, t.y) for t in selected)} "
                    f"queued={[(t.x, t.y, d) for t, d in queue]}"
                )
            for neighbor in tile.movable:
                if neighbor in island.tile_set and neighbor not in distances:
                    distances[neighbor] = dist + 1
                    queue.append((neighbor, dist + 1))
                    if self.log_debug:
                        logbook.warning(
                            f"FE_DIAG_ORDER_PARTIAL_GATHER_ENQUEUE island={island.unique_id} "
                            f"from={(tile.x, tile.y)} neighbor={(neighbor.x, neighbor.y)} dist={dist + 1}"
                        )

        if self.log_debug:
            logbook.info(
                f'_select_partial_gather_tiles: island {island.unique_id} '
                f'(tiles={island.tile_count}) -> gathering {len(selected)} tiles: '
                f'{" | ".join(f"{t.x},{t.y}" for t in sorted(selected, key=lambda t: (t.x, t.y)))}'
            )
            logbook.info(
                f'  exit_points={len(exit_points)}, other_friendly_ids={other_friendly_island_ids}, capture_ids={capture_island_ids}'
            )

        return selected
