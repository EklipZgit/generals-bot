"""
    @ Travis Drake (EklipZ) eklipz.io - tdrake0x45 at gmail)
    April 2017
    Generals.io Automated Client - https://github.com/harrischristiansen/generals-bot
    EklipZ bot - Tries to play generals lol
"""

from __future__ import annotations

import itertools
import typing
from collections import deque
from dataclasses import dataclass, field

import numpy as np

import DebugHelper
import SearchUtils
from Algorithms import MapSpanningUtils
from Army import Army
from BoardAnalyzer import BoardAnalyzer
from Interfaces import MapMatrixInterface, TileSet
from Models import Move
from MapMatrix import MapMatrix, MapMatrixSet, TileSet
from PerformanceTimer import PerformanceTimer
from SearchUtils import *
from FfaGeneralPlacement import FfaGeneralPlacement, FillableComponentData, GeneralLandEvidence
from Path import Path
from base.client.map import (
    MAX_ALLY_SPAWN_DISTANCE,
    MIN_ALLY_SPAWN_DISTANCE,
    MODIFIER_TORUS,
    GeneralTrade,
    Player,
    Tile,
    TileDelta,
    TILE_OBSTACLE,
    normalize_spawn_fairness_option)

if typing.TYPE_CHECKING:
    from Strategy.OpponentTracker import OpponentTracker
    from Strategy.WinConditionAnalyzer import CityOwnershipTransfer


EMERGENCE_DISTANCE_BONUS_EXPONENT: float = 0.5
EMERGENCE_DISTANCE_BONUS_ENABLED: bool = True
SPAWN_FAIRNESS_ENABLED: bool = True
SPAWN_FAIRNESS_MIN_RELAXATION_ATTEMPTS: int = 20
SPAWN_FAIRNESS_REACH_PROBABILITY_CUTOFF: float = 1e-4
SPAWN_FAIRNESS_PREDICTION_SCALE: float = 20.0
SPAWN_FAIRNESS_ELIMINATION_MARGIN: float = 0.1
SPAWN_FAIRNESS_HUNTING_SCALE: float = 2.0
SPAWN_FAIRNESS_MAX_DEPTH: int = 15
SPAWN_FAIRNESS_MAX_PAIR_SAMPLES: int = 1_000_000
# Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - emergences should lie on shortest paths from the enemy general toward us; soft-penalize candidates that cannot explain them.
EMERGENCE_PATH_CONSISTENCY_ENABLED: bool = True
EMERGENCE_PATH_CONSISTENCY_FLOOR: float = 0.2
"""Minimum fraction of emergence-locality credit a candidate keeps regardless of off-route penalty."""
EMERGENCE_PATH_CONSISTENCY_PRECONTACT_SCALE: float = 20.0
EMERGENCE_PATH_CONSISTENCY_CITY_DECAY: float = 0.5
EMERGENCE_PATH_CONSISTENCY_UNRECAPTURED_WEIGHT: float = 0.5
# Floor fractions for the thresholded fairEd x gate general-prediction pick.
# Measured best of ~800 candidate metrics on the 300-replay / 36,748-turn
# exact-live-state corpus (LiveGameAnalysis/ScanReplaysForGeneralPrediction):
# value(tile) = clip(fairEd - 0.85*max_fairEd, 0) * clip(gate - 0.20*max_gate, 0)
# scored 3.50 worst-case distance / 17.0% hit vs the additive composite's
# 4.78 / 7.8% and the previous 18-game champion's 4.00 / 11.3%.
GENERAL_PREDICTION_FAIR_ED_FLOOR_FRACTION: float = 0.85
GENERAL_PREDICTION_GATE_FLOOR_FRACTION: float = 0.20
# Corpus-calibrated confidence floors for SOFT general-position elimination
# (LiveGameAnalysis/AnalyzeGeneralPredictionElimination.py — emg3 replay
# corpus, 325 game-perspective evals / ~59k metric turns): zero truth kills at
# fair3 < 0.45 absolute in every emergence phase, and at edBonus < 0.40*max /
# fairEd < 0.35*max once the enemy has >= 8 emergence sources. Below 8 sources
# sparse emergence evidence legitimately leaves the real general far from the
# recorded sources (the clauses DO kill truth there), so they stay gated off.
SOFT_GEN_ELIM_FAIR3_FLOOR: float = 0.45
SOFT_GEN_ELIM_EDB_REL_FLOOR: float = 0.40
SOFT_GEN_ELIM_FAIRED_REL_FLOOR: float = 0.35
SOFT_GEN_ELIM_MIN_SOURCES: int = 8
# The corpus qualifying gate required > 14 valid candidates per evaluated
# turn; the floors were never validated on nearly-collapsed sets.
SOFT_GEN_ELIM_MIN_CANDIDATES: int = 14


@dataclass(slots=True)
class EmergenceDistanceSums:
    distance_sum: MapMatrixInterface[int]
    reach_count: MapMatrixInterface[int]
    source_tiles: set[Tile]
    # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - per-source blocked-BFS distance matrices needed by the path-consistency detour calculation.
    source_distances: typing.Dict[Tile, MapMatrixInterface[int]] = field(default_factory=dict)


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - keep the server score formula independently testable.
def spawn_fairness_score_from_counts(counts_by_distance: typing.Sequence[int]) -> float:
    """Score a spawn from server-compatible distance counts."""
    countsByDistance = list(counts_by_distance)
    countsByDistance[1] = min(3, countsByDistance[1])
    currentRangeValue = int(1.18 ** SPAWN_FAIRNESS_MAX_DEPTH)
    score = 0.0
    for distance in range(1, SPAWN_FAIRNESS_MAX_DEPTH):
        score += currentRangeValue * countsByDistance[distance]
        currentRangeValue /= 1.18 if distance < 7 else 1.10
        if distance < 5:
            currentRangeValue /= 1.6
    return score


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_threshold_option_semantics_and_relaxation - match the server's per-attempt fairness relaxation.
def spawn_fairness_threshold(fairness_option: float, attempt_index: int) -> float:
    """Return the server's 1v1 pair-acceptance threshold at an attempt index."""
    relaxedOption = fairness_option - 0.005 * attempt_index
    return 1.0 - (1.0 - relaxedOption) ** 4.0 - 0.02


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - compare score pairs with the server's symmetric ratio.
def spawn_fairness_ratio(first_score: float, second_score: float) -> float:
    """Return the symmetric lower-to-higher spawn score ratio."""
    return min(
        first_score / max(1.0, second_score),
        second_score / max(1.0, first_score))


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - classify accepted pairs using the authoritative threshold.
def spawn_fairness_pair_is_accepted(
        first_score: float,
        second_score: float,
        fairness_option: float,
        attempt_index: int) -> bool:
    """Return whether a score pair passes the server threshold."""
    threshold = spawn_fairness_threshold(fairness_option, attempt_index)
    return threshold <= 0.0 or spawn_fairness_ratio(first_score, second_score) >= threshold


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_weight_band_and_negative_weights_eliminate_candidates - preserve linear weights below zero instead of clamping them.
def spawn_fairness_weight(
        ratio: float,
        threshold_base: float,
        threshold_min: float) -> float:
    """Map a fairness ratio to its unbounded spawn-location weight."""
    if ratio >= threshold_base:
        return 1.0
    return (ratio - threshold_min) / (threshold_base - threshold_min)


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_prediction_contribution_clamps_negative_weights - keep fairness prediction contribution non-negative.
def spawn_fairness_prediction_value(weight: float) -> float:
    """Return the configured positive-only prediction contribution of a weight."""
    return max(0.0, weight) * SPAWN_FAIRNESS_PREDICTION_SCALE


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_hunting_contribution_uses_two_emergence_scale - scale hunting-path fairness to two unit emergence contributions.
def spawn_fairness_hunting_value(weight: float) -> float:
    """Return the positive-only spawn-fairness hunting contribution."""
    return max(0.0, weight) * SPAWN_FAIRNESS_HUNTING_SCALE


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_turn_one_computation_stays_below_150ms - estimate the server's relaxation level from separated ordered spawn pairs.
# The server retries up to 1000 times and T reaches zero near attempt 99 for the default option; use the rare-reach level as the effective zero, with a 20-attempt floor to protect the true spawn from estimate error.
def estimate_spawn_fairness_relaxation(
        scores: typing.Sequence[float],
        coordinates: typing.Sequence[tuple[int, int]],
        fairness_option: float) -> tuple[int, float]:
    """Estimate the final useful threshold using ordered valid-spawn pairs."""
    scoreValues = np.asarray(scores, dtype=np.float64)
    coordinateValues = np.asarray(coordinates, dtype=np.int32)
    tileCount = scoreValues.size
    if tileCount == 0:
        firstZeroAttempt = 0
        return firstZeroAttempt, spawn_fairness_threshold(fairness_option, firstZeroAttempt)

    pairCount = tileCount * tileCount
    if pairCount > SPAWN_FAIRNESS_MAX_PAIR_SAMPLES:
        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_turn_one_computation_stays_below_150ms - sample ordered pairs by stable flat indices to cap large-map memory and work.
        flattenedPairIndexes = np.linspace(
            0,
            pairCount - 1,
            num=SPAWN_FAIRNESS_MAX_PAIR_SAMPLES,
            dtype=np.int64)
        firstIndexes = flattenedPairIndexes // tileCount
        secondIndexes = flattenedPairIndexes % tileCount
        firstScores = scoreValues[firstIndexes]
        secondScores = scoreValues[secondIndexes]
        distanceX = np.abs(
            coordinateValues[firstIndexes, 0] - coordinateValues[secondIndexes, 0])
        distanceY = np.abs(
            coordinateValues[firstIndexes, 1] - coordinateValues[secondIndexes, 1])
    else:
        firstScores = scoreValues[:, np.newaxis]
        secondScores = scoreValues[np.newaxis, :]
        distanceX = np.abs(
            coordinateValues[:, np.newaxis, 0] - coordinateValues[np.newaxis, :, 0])
        distanceY = np.abs(
            coordinateValues[:, np.newaxis, 1] - coordinateValues[np.newaxis, :, 1])

    pairRatios = np.minimum(
        firstScores / np.maximum(1.0, secondScores),
        secondScores / np.maximum(1.0, firstScores))
    eligiblePairRatios = pairRatios[(distanceX + distanceY) >= 15]
    eligiblePairCount = eligiblePairRatios.size

    firstZeroAttempt = 0
    while spawn_fairness_threshold(fairness_option, firstZeroAttempt) > 0.0:
        firstZeroAttempt += 1

    reachProbability = 1.0
    smallestRareAttempt: int | None = None
    for attempt in range(firstZeroAttempt + 1):
        if reachProbability < SPAWN_FAIRNESS_REACH_PROBABILITY_CUTOFF:
            smallestRareAttempt = attempt
            break
        if attempt == firstZeroAttempt:
            break
        threshold = spawn_fairness_threshold(fairness_option, attempt)
        acceptedPairCount = int(np.count_nonzero(eligiblePairRatios >= threshold))
        acceptanceChance = (
            acceptedPairCount / eligiblePairCount
            if eligiblePairCount > 0
            else 0.0)
        reachProbability *= 1.0 - acceptanceChance

    nMax = firstZeroAttempt
    if smallestRareAttempt is not None:
        nMax = min(
            firstZeroAttempt,
            max(SPAWN_FAIRNESS_MIN_RELAXATION_ATTEMPTS, smallestRareAttempt))
    return nMax, spawn_fairness_threshold(fairness_option, nMax)


@dataclass(slots=True)
class SpawnFairnessAnalysis:
    """Summary of the per-tile spawn-fairness analysis for one enemy player."""
    weights: MapMatrix[float]
    our_score: float
    threshold_base: float
    threshold_min: float
    n_max: int
    fairness_option: float
    active: bool


class PlayerAggressionTracker(object):
    def __init__(self, index):
        self.player = index


class ArmyTracker(object):
    def __init__(self, map: MapBase, perfTimer: PerformanceTimer | None = None, opponentTracker: OpponentTracker | None = None):
        self.connectedByPlayer: typing.List[TileSet] = [set() for p in map.players]
        self.coreConnectedByPlayer: typing.List[TileSet] = [set() for p in map.players]
        """Connected by player except with ends trimmed to just the core of the graph."""

        self.perf_timer: PerformanceTimer = perfTimer
        if self.perf_timer is None:
            self.perf_timer = PerformanceTimer()
        self.player_moves_this_turn: typing.Set[int] = set()
        self.map: MapBase = map
        self.opponent_tracker: OpponentTracker | None = opponentTracker
        self.general: Tile = map.generals[map.player_index]

        self.log_debug = False

        self.armies: typing.Dict[Tile, Army] = {}
        """Actual armies. During a scan, this stores the armies that haven't been dealt with since last turn, still."""

        self.initial_expansion_tile_counts: typing.List[int] = [0 for p in self.map.players]
        """Tile count each enemy had when cityCount first reached 2 (one real city plus the general)."""
        self.initial_expansion_tile_count_turns: typing.List[int] = [0 for p in self.map.players]
        """Turn when initial_expansion_tile_counts was observed for each player."""
        # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests.test_first25_paired_combat_losses_are_counted_once_for_both_players -
        # first-25 spawn geometry uses land plus PROVEN paired player-combat losses. Track only exactly matching
        # opposing army-loss deltas so one-sided neutral-city spend cannot masquerade as expansion evidence.
        self.first25_annihilated_army_by_player: typing.List[int] = [0 for p in self.map.players]
        """Cumulative per-player army annihilated in exactly paired player combat through turn 50."""
        self.first25_annihilated_army_last_turn: int = 0
        """Last turn the first-25 combat-loss accumulator processed; prevents duplicate scans double-counting."""
        self.large_first_emergence_weighted_players: typing.Set[int] = set()
        """Players whose first large already-city emergence received the tile-count-budget fog weighting."""
        self.large_first_emergence_weighted_turns: typing.Dict[int, int] = {}
        """player -> turn of that weighting, so same-turn concrete-emergence handling does not overwrite it."""

        self.should_recalc_fog_land_by_player: typing.List[bool] = [True for p in self.map.players]

        self.unaccounted_tile_diffs: typing.Dict[Tile, int] = {}
        """
        Used to keep track of messy army interaction diffs discovered when determining an army didn't
        do exactly what was expected to use to infer what armies on adjacent tiles did.
        Negative numbers mean attacked by opp, (or opp tile attacked by friendly army).
        Positive would mean ally merged with our army (or enemy ally merged with enemy army...?)
        """

        self.valid_general_positions_by_player: typing.List[MapMatrixSet] = [MapMatrixSet(map) for _ in self.map.players]
        """The true/false matrix of valid general positions by player"""
        # Inactive fairness is a neutral 1.0 weight on every tile (FFA, 2v2,
        # custom, option-0 1v1): it never discriminates, so calculations can
        # use the weights unconditionally instead of branching on the flag.
        self.spawn_fairness_weights_by_player: typing.List[MapMatrix[float]] = [
            MapMatrix(self.map, 1.0)
            for _ in self.map.players
        ]
        self.spawn_fairness_active: bool = self._is_spawn_fairness_active()
        self.spawn_fairness_initialized: bool = False
        self.spawn_fairness_legacy_notice_logged: bool = False
        self.spawn_fairness_eliminated_tiles_by_player: list[set[Tile]] = [
            set()
            for _ in self.map.players
        ]

        self.soft_eliminated_general_tiles_by_player: list[set[Tile]] = [
            set()
            for _ in self.map.players
        ]
        """Tiles removed by the corpus-calibrated confidence-floor clauses
        (fair3/edBonus/fairEd) rather than hard proof. An over-elimination
        reset restores them once and permanently disables the soft eliminator
        for that player, so they can never be re-eliminated by metric floors
        afterward (serialized so the same bookkeeping survives a resume)."""

        self.general_soft_elimination_disabled: set[int] = set()
        """Players whose soft general eliminator is shut off after an
        over-elimination reset. A collapsed candidate set is player-level
        proof the evidence diverged from the calibrated floors for this game,
        so the whole eliminator - not just the restored tiles - is disabled,
        mirroring the +2 emergence-distance bump that weakens the entire
        hard-limit model on reset. Serialized: a resume must not re-enable a
        proven-bad eliminator."""

        self._soft_fair3_evaluated: set[int] = set()
        """fair3 is a static absolute floor (weights never change), so it only
        needs one pass per player; subsequent calls skip it. Not serialized -
        re-running post-resume is idempotent over already-eliminated tiles."""

        self._soft_elim_dist_to_us: MapMatrixInterface[int] | None = None
        """Turn-keyed cache of distance-to-our-general shared across enemies by
        the soft eliminator's expected-distance normalization."""
        self._soft_elim_dist_turn: int = -1

        #
        # self.player_fog_connections: typing.List[typing.Set[Tile]] = [set() for player in self.map.players]
        # """The tiles we assume are connecting """

        self.tiles_ever_owned_by_player: typing.List[typing.Set[Tile]] = [set([t for t in player.tiles if t.visible or t.discovered]) for player in self.map.players]
        """The set of tiles that we've ever seen owned by a player. TODO exclude tiles from player captures...?"""

        self.seen_tiles_by_player: typing.List[MapMatrixSet] = [MapMatrixSet(self.map) for _ in self.map.players]
        self.visible_tiles_by_player: typing.List[MapMatrixSet] = [MapMatrixSet(self.map) for _ in self.map.players]
        self.seen_tiles_by_player.append(MapMatrixSet(self.map))  # neutral cant see anything
        self.visible_tiles_by_player.append(MapMatrixSet(self.map))  # neutral cant see anything
        for t in self.map.tiles_by_index:
            for v in t.visibleTo:
                if v.player >= 0:
                    self.visible_tiles_by_player[v.player].raw[t.tile_index] = True
                    if v.visible:
                        self.seen_tiles_by_player[v.player].raw[t.tile_index] = True

        self.uneliminated_emergence_events: typing.List[typing.Dict[Tile, int]] = [{} for player in self.map.players]
        """The set of emergence events that have resulted in general location restrictions in the past and have not been dropped in favor of more restrictive restrictions."""

        self.unrecaptured_emergence_events: typing.List[typing.Set[Tile]] = [set() for player in self.map.players]
        """The set of emergence events from which an army emerged and the target player still owns the tile. ONLY counts when we didn't find an obvious emergence path for the player."""

        self.emergence_distance_sums_by_player: typing.List[EmergenceDistanceSums] = [
            EmergenceDistanceSums(
                distance_sum=MapMatrix(self.map, 0),
                reach_count=MapMatrix(self.map, 0),
                source_tiles=set())
            for _ in self.map.players
        ]

        self.discovered_enemy_land_connector_tiles: typing.List[typing.Set[Tile]] = [set() for player in self.map.players]

        self.uneliminated_emergence_event_city_perfect_info: typing.List[typing.Set[Tile]] = [set() for player in self.map.players]
        """Whether a given emergence event had perfect city info or not."""

        self.pathed_fog_emergence_tiles = set()
        """Tiles that have been pathed successfully with good paths and thus have no emergence associated with them. Reset each turn."""

        self.seen_player_lookup: typing.List[bool] = [False for player in self.map.players]
        """Whether a player has been seen."""

        self.is_long_spawns: bool = len(self.map.players) == 2

        self.min_spawn_distance: int = 9
        if self.is_long_spawns:
            self.min_spawn_distance = 15
        if self.map.is_2v2:
            self.min_spawn_distance = 15

        if self.map.is_custom_map:
            self.min_spawn_distance = 1

        self._initialize_viable_general_positions()

        self.player_launch_timings = [0 for _ in self.map.players]
        self.skip_emergence_tile_pathings = set()

        self.updated_city_tiles: typing.Set[Tile] = set()
        self.unconnectable_tiles: typing.List[typing.Set[Tile]] = [set() for p in self.map.players]
        self.player_connected_tiles: typing.List[typing.Set[Tile]] = [set() for p in self.map.players]
        self.fog_disproved_tiles_by_player: typing.List[typing.Set[Tile]] = [set() for p in self.map.players]
        """Fog tiles that neutral-discovery floods (drop_incorrect_player_fog_around) claimed as closer to
        proven-neutral ground than to this player's evidence, so the fog-land fill must not convert them
        into temp predictions for the player. They may still be pathed through for connectivity - only
        conversion is disproved. Entries are dropped lazily once the tile is discovered or visible."""
        self.players_with_incorrect_tile_predictions: typing.Set[int] = set()
        """Cities that were revealed or changed players or mountains that were fog-guess-cities will get stuck here during map updates."""

        self.lastMove: Move | None = None
        self.track_threshold: int = 3
        """Minimum tile value required to track an 'army' for performance reasons."""
        self.update_track_threshold()

        self._flipped_tiles: typing.Set[Tile] = set()
        """Tracks any tile that changed players on a given turn"""

        self._flipped_by_army_tracker_this_turn: typing.List[typing.Tuple[int, Tile]] = []
        """The list of all (oldOwner,tile)s that were updated by armyTracker this turn."""

        self.fogPaths = []
        self._rejected_fog_source_generals: set[Tile] = set()
        self._unresolved_fog_land_directions: dict[Tile, Tile] = {}
        # TODO replace me with mapmatrix, emergenceLocationMap\[([^\]]+).x\]\[[^\]]+.y\]  -> emergenceLocationMap[$1]
        self.emergenceLocationMap: typing.List[MapMatrixInterface[float]] = [MapMatrix(self.map, 0.0) for z in range(len(self.map.players))]
        """List by player of emergence values."""

        self.player_targets: typing.List[Tile] = []
        """The list of tiles we expect an enemy player might be trying to attack."""

        self.notify_unresolved_army_emerged: typing.List[typing.Callable[[Tile], None]] = []
        self.notify_army_moved: typing.List[typing.Callable[[Army], None]] = []

        self.player_aggression_ratings = [PlayerAggressionTracker(z) for z in range(len(self.map.players))]
        self.lastTurn = -1
        self.decremented_fog_tiles_this_turn: typing.Set[Tile] = set()
        self.dropped_fog_tiles_this_turn: typing.Set[Tile] = set()
        self.fog_back_push_touched_tiles_this_turn: typing.Set[Tile] = set()
        self._over_elimination_resets_in_progress: typing.Set[int] = set()
        """Players currently inside a _check_over_elimination reset + re-limit cycle. The reset
        re-limits all recorded emergence events, which can itself trigger _check_over_elimination;
        this set prevents that mutual recursion from running forever when the reset cannot restore
        a surviving candidate set (live RecursionError, ffa 1rMOTScJ5 t129 / 1v1 icLXQIWYa t290)."""
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
        # while the emergence loop is recording new events, _check_over_elimination calls are
        # deferred so every emergence is processed into uneliminated_emergence_events BEFORE any
        # reset+re-limit runs once per player at the end of the scan; otherwise each new event can
        # trigger a re-limit of every prior event (O(events x map-wide BFS) on mass reveals).
        self._defer_emergence_over_elim_checks: bool = False
        self._deferred_over_elim_players: typing.Set[int] = set()
        self._fog_emergence_players_this_turn: typing.Set[int] = set()
        self._boardAnalysis: BoardAnalyzer | None = None

        # Joint FFA predicted-general placement state. ffa_general_land_evidence holds
        # per-player observed-land records frozen at first sighting (weights derive from
        # the frozen player tile count, witnessed transfers weigh zero);
        # ffa_land_evidence_revision is the cache signature component bumped on every
        # evidence mutation; ffa_general_placement owns positions/conflicts/score_loss.
        # Tests: UnitTests/test_FfaGeneralPlacement.py,
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals
        self.ffa_general_land_evidence: typing.List[typing.Dict[Tile, GeneralLandEvidence]] = [
            {} for _ in self.map.players]
        self.ffa_land_evidence_revision: int = 0
        self.ffa_general_placement: FfaGeneralPlacement = FfaGeneralPlacement()

    # UnitTests/test_ArmyTrackerEmergence.py::test_discount_counts_transitive_alias_component_once
    def get_recently_tracked_fog_army_amount(self, player: int, max_age: int = 5) -> int:
        """Estimate how much of an opponent's fog army risk is stale tracked stacks.

        Linked components are built over Army.entangledArmies (symmetric: fog splits
        record the link on both sides, but we union both directions defensively and
        armies are identity-hashable so names/letters are irrelevant). Each component
        contributes the single largest eligible member estimate once - real
        independent split stacks are separate components and still each count, while
        aliases of the same stack are never double-counted. A member is eligible when
        it is hidden, was concretely seen (last_seen_turn > 0), and that sighting is
        within max_age turns. Returns the summed per-component discounts unclamped;
        callers apply max(0, ...) to their own estimates.
        """
        active = {army for army in self.armies.values() if army.player == player and not army.scrapped}
        neighbors: dict[Army, set[Army]] = {army: set() for army in active}
        for army in active:
            for other in army.entangledArmies:
                if other in active:
                    neighbors[army].add(other)
                    neighbors[other].add(army)

        visited: set[Army] = set()
        total = 0
        for army in active:
            if army in visited:
                continue
            component: list[Army] = []
            stack = [army]
            while stack:
                current = stack.pop()
                if current in visited:
                    continue
                visited.add(current)
                component.append(current)
                stack.extend(neighbors[current] - visited)
            eligible = [
                member for member in component
                if not member.tile.visible
                and member.last_seen_turn > 0
                and 0 < self.map.turn - member.last_seen_turn <= max_age
            ]
            total += max(0, max(
                (member.entangledValue if member.entangledValue is not None else member.value
                 for member in eligible),
                default=0,
            ))
        return total

    def __getstate__(self):
        state = self.__dict__.copy()

        if 'notify_unresolved_army_emerged' in state:
            del state['notify_unresolved_army_emerged']

        if 'notify_army_moved' in state:
            del state['notify_army_moved']

        if 'perf_timer' in state:
            del state['perf_timer']

        if 'opponent_tracker' in state:
            del state['opponent_tracker']

        # if '_boardAnalysis' in state:
        #     del state['_boardAnalysis']

        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self.notify_unresolved_army_emerged = []
        self.notify_army_moved = []
        self.opponent_tracker = None

        if 'discovered_enemy_land_connector_tiles' not in self.__dict__:
            self.discovered_enemy_land_connector_tiles = [set() for player in self.map.players]

        # UnitTests/test_fix_armytracker_crashes.py - serialized tracker states saved before the
        # re-entrancy guard existed lack this field; rehydrate so _check_over_elimination doesn't
        # AttributeError on old save data.
        if '_over_elimination_resets_in_progress' not in self.__dict__:
            self._over_elimination_resets_in_progress = set()

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
        # same rehydration need for the deferred over-elimination check fields.
        if '_defer_emergence_over_elim_checks' not in self.__dict__:
            self._defer_emergence_over_elim_checks = False
        if '_deferred_over_elim_players' not in self.__dict__:
            self._deferred_over_elim_players = set()
        if '_fog_emergence_players_this_turn' not in self.__dict__:
            self._fog_emergence_players_this_turn = set()

        if 'emergence_distance_sums_by_player' not in self.__dict__:
            self.emergence_distance_sums_by_player = [
                EmergenceDistanceSums(
                    distance_sum=MapMatrix(self.map, 0),
                    reach_count=MapMatrix(self.map, 0),
                    source_tiles=set())
                for _ in self.map.players
            ]
        else:
            for distanceSums in self.emergence_distance_sums_by_player:
                distanceSums.distance_sum.raw = [0] * len(self.map.tiles_by_index)
                distanceSums.reach_count.raw = [0] * len(self.map.tiles_by_index)
                distanceSums.source_tiles.clear()

        if 'spawn_fairness_weights_by_player' not in self.__dict__:
            self.spawn_fairness_weights_by_player = [
                MapMatrix(self.map, 1.0)
                for _ in self.map.players
            ]
            self.spawn_fairness_active = self._is_spawn_fairness_active()
            self.spawn_fairness_initialized = False
        else:
            if 'spawn_fairness_active' not in self.__dict__:
                self.spawn_fairness_active = self._is_spawn_fairness_active()
            if 'spawn_fairness_initialized' not in self.__dict__:
                self.spawn_fairness_initialized = True
        if 'spawn_fairness_legacy_notice_logged' not in self.__dict__:
            self.spawn_fairness_legacy_notice_logged = False
        if 'spawn_fairness_eliminated_tiles_by_player' not in self.__dict__:
            self.spawn_fairness_eliminated_tiles_by_player = [
                set()
                for _ in self.map.players
            ]

        # Serialized before the soft-elimination subsystem existed: default to
        # empty bookkeeping and re-enabled; the serialized valid set and the
        # disabled flag (when present) keep real state authoritative.
        if 'soft_eliminated_general_tiles_by_player' not in self.__dict__:
            self.soft_eliminated_general_tiles_by_player = [
                set()
                for _ in self.map.players
            ]
        if 'general_soft_elimination_disabled' not in self.__dict__:
            self.general_soft_elimination_disabled = set()
        if '_soft_fair3_evaluated' not in self.__dict__:
            self._soft_fair3_evaluated = set()
        if '_soft_elim_dist_to_us' not in self.__dict__:
            self._soft_elim_dist_to_us = None
            self._soft_elim_dist_turn = -1

        if 'initial_expansion_tile_count_turns' not in self.__dict__:
            self.initial_expansion_tile_count_turns = [0 for _ in self.map.players]
        if 'first25_annihilated_army_by_player' not in self.__dict__:
            self.first25_annihilated_army_by_player = [0 for _ in self.map.players]
        if 'first25_annihilated_army_last_turn' not in self.__dict__:
            # Legacy resumes have no reliable per-turn combat history; do not reinterpret the
            # resume turn's stale score deltas as a fresh collision.
            self.first25_annihilated_army_last_turn = self.map.turn
        if 'large_first_emergence_weighted_players' not in self.__dict__:
            self.large_first_emergence_weighted_players = set()
        if 'large_first_emergence_weighted_turns' not in self.__dict__:
            self.large_first_emergence_weighted_turns = {}

        # Fixtures serialized before the FFA placement subsystem existed have no
        # evidence keys; bootstrap then rebuilds them from actually-discovered
        # enemy-owned tiles only (never fog-inferred ownership).
        if 'ffa_general_land_evidence' not in self.__dict__:
            self.ffa_general_land_evidence = [{} for _ in self.map.players]
        if 'ffa_land_evidence_revision' not in self.__dict__:
            self.ffa_land_evidence_revision = 0
        if 'ffa_general_placement' not in self.__dict__:
            self.ffa_general_placement = FfaGeneralPlacement()

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_fairness_is_inactive_for_ffa_and_custom_maps - gate the signal to known-general standard 1v1 maps only.
    def _is_spawn_fairness_active(self) -> bool:
        """Return whether this map uses the supported 1v1 spawn-fairness model."""
        if not SPAWN_FAIRNESS_ENABLED:
            return False
        if len(self.map.players) != 2 or self.map.is_2v2 or self.map.is_custom_map:
            return False
        if self.map.is_player_on_team_with(0, 1):
            return False
        return self.map.generals[self.map.player_index] is not None

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - classify mountains, cities, lookouts, and observatories as spawn-time walls.
    def _is_spawn_fairness_wall(self, tile: Tile) -> bool:
        """Classify spawn-time terrain walls using tile-model fields available to the bot."""
        return (
            tile.isObstacle
            or tile.isMountain
            or tile.isCity
            or tile.isLookout
            or tile.isObservatory)

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - mirror valid generated spawns by requiring a non-wall exit.
    def _get_valid_spawn_fairness_tiles(self) -> list[Tile]:
        """Return plain-land spawn candidates with at least one open exit."""
        validSpawnTiles: list[Tile] = []
        for tile in self.map.tiles_by_index:
            if self._is_spawn_fairness_wall(tile):
                continue
            if not any(
                    not self._is_spawn_fairness_wall(neighbor)
                    for neighbor in tile.movable):
                continue
            validSpawnTiles.append(tile)
        return validSpawnTiles

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - mirror the server's depth-15 BFS through spawn-time empty terrain.
    def count_spawn_fairness_distances(self, general: Tile) -> list[int]:
        """Count reachable spawn-time land tiles at distances zero through fourteen."""
        countsByDistance = [0] * SPAWN_FAIRNESS_MAX_DEPTH
        distances = [-1] * len(self.map.tiles_by_index)
        distances[general.tile_index] = 0
        frontier: deque[Tile] = deque([general])

        while frontier:
            current = frontier.popleft()
            currentDistance = distances[current.tile_index]
            countsByDistance[currentDistance] += 1
            nextDistance = currentDistance + 1
            if nextDistance == SPAWN_FAIRNESS_MAX_DEPTH:
                continue

            for neighbor in current.movable:
                neighborIndex = neighbor.tile_index
                if distances[neighborIndex] != -1:
                    continue
                if self._is_spawn_fairness_wall(neighbor):
                    continue
                distances[neighborIndex] = nextDistance
                frontier.append(neighbor)

        return countsByDistance

    def score_spawn_fairness_tile(self, tile: Tile) -> float:
        """Return the server-compatible spawn fairness score for a map tile."""
        return spawn_fairness_score_from_counts(
            self.count_spawn_fairness_distances(tile))

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_server_reference_scores_and_acceptance - build the whole-game matrix from the candidate score and retry-threshold model.
    def build_spawn_fairness_analysis(self) -> SpawnFairnessAnalysis:
        """Compute candidate weights and the estimated server relaxation point."""
        weights = MapMatrix(self.map, 0.0)
        fairnessOption = normalize_spawn_fairness_option(
            self.map.spawn_fairness_option)
        thresholdBase = spawn_fairness_threshold(fairnessOption, 0)

        if not self._is_spawn_fairness_active():
            return SpawnFairnessAnalysis(
                weights=weights,
                our_score=0.0,
                threshold_base=thresholdBase,
                threshold_min=thresholdBase,
                n_max=0,
                fairness_option=fairnessOption,
                active=False)

        ourGeneral = self.map.generals[self.map.player_index]
        if ourGeneral is None:
            return SpawnFairnessAnalysis(
                weights=weights,
                our_score=0.0,
                threshold_base=thresholdBase,
                threshold_min=thresholdBase,
                n_max=0,
                fairness_option=fairnessOption,
                active=False)

        validSpawnTiles = self._get_valid_spawn_fairness_tiles()
        scores = [
            self.score_spawn_fairness_tile(tile)
            for tile in validSpawnTiles
        ]
        ourScore = self.score_spawn_fairness_tile(ourGeneral)
        coordinates = [
            (tile.x, tile.y)
            for tile in validSpawnTiles
        ]
        nMax, thresholdMin = estimate_spawn_fairness_relaxation(
            scores,
            coordinates,
            fairnessOption)

        for tile, score in zip(validSpawnTiles, scores):
            ratio = spawn_fairness_ratio(score, ourScore)
            weights.raw[tile.tile_index] = spawn_fairness_weight(
                ratio,
                thresholdBase,
                thresholdMin)

        return SpawnFairnessAnalysis(
            weights=weights,
            our_score=ourScore,
            threshold_base=thresholdBase,
            threshold_min=thresholdMin,
            n_max=nMax,
            fairness_option=fairnessOption,
            active=True)

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_serialization_round_trip_and_missing_matrix_rebuild - compute once at spawn-in and reapply negative eliminations after legacy state loads.
    def initialize_spawn_fairness_weights(self, apply_eliminations: bool = True) -> SpawnFairnessAnalysis:
        """Compute and store the enemy spawn-fairness matrix for this game.

        Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend
        - when a resume already serializes ``bValidGeneralPos``, that matrix is the
        authoritative record of every elimination live play had applied
        (spawn-fairness included). Recomputing weights on the resume-turn map
        state and re-eliminating on top of it is wrong: revealed cities,
        mountains, and fog-guessed undiscovered obstacles all read as walls in
        the recompute BFS, so mid-game resumes produce stricter weights than
        the spawn-time computation live play used, silently dropping candidate
        positions the live game still considered valid (including the true
        general tile). ``apply_eliminations=False`` keeps the recomputed
        weights for scoring/prediction while trusting the serialized set for
        candidacy."""
        analysis = self.build_spawn_fairness_analysis()
        self.spawn_fairness_active = analysis.active
        if analysis.active:
            enemyPlayer = 1 - self.map.player_index
            self._reset_spawn_fairness_eliminated_tiles(enemyPlayer)
            self.spawn_fairness_weights_by_player[enemyPlayer] = analysis.weights
        else:
            for playerIndex in range(len(self.spawn_fairness_weights_by_player)):
                self._reset_spawn_fairness_eliminated_tiles(playerIndex)
                self.spawn_fairness_weights_by_player[playerIndex] = MapMatrix(
                    self.map,
                    1.0)
        self.spawn_fairness_initialized = True
        if apply_eliminations:
            self.eliminate_negative_spawn_fairness_positions()
            for player in self.map.players:
                self.eliminate_low_confidence_general_positions(player.index)
        return analysis

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_weight_band_and_negative_weights_eliminate_candidates - remove rejected candidates after the existing minimum-distance filter.
    def eliminate_negative_spawn_fairness_positions(self) -> None:
        """Remove negative-weight tiles from the enemy's valid general positions.

        With inactive fairness the matrix is uniformly 1.0 (neutral), so this
        scan simply removes nothing — no active-flag branch is needed."""
        enemyPlayer = 1 - self.map.player_index
        weights = self.spawn_fairness_weights_by_player[enemyPlayer]
        validPositions = self.valid_general_positions_by_player[enemyPlayer]
        negativeCount = 0
        examples: list[str] = []
        for tile in self.map.tiles_by_index:
            if weights.raw[tile.tile_index] >= -SPAWN_FAIRNESS_ELIMINATION_MARGIN:
                continue
            negativeCount += 1
            if validPositions.raw[tile.tile_index]:
                self.spawn_fairness_eliminated_tiles_by_player[enemyPlayer].add(tile)
            validPositions.raw[tile.tile_index] = False
            if len(examples) < 5:
                examples.append(str(tile))

        if negativeCount > 0:
            logbook.info(
                f'SPAWN_FAIRNESS_ELIMINATION player={enemyPlayer} '
                f'negativeTiles={negativeCount} examples={examples}')

    def _get_soft_elim_dist_to_us(
            self,
            ourGeneral: Tile) -> MapMatrixInterface[int]:
        """Turn-keyed distance matrix to our general, shared across enemies for
        the soft eliminator's per-enemy expected-distance normalization."""
        if (self._soft_elim_dist_to_us is None
                or self._soft_elim_dist_turn != self.map.turn):
            self._soft_elim_dist_to_us = (
                self.map.get_distance_matrix_including_obstacles(ourGeneral))
            self._soft_elim_dist_turn = self.map.turn
        return self._soft_elim_dist_to_us

    def eliminate_low_confidence_general_positions(self, player: int) -> None:
        """Soft-eliminate valid general positions below the corpus-calibrated
        confidence floors.

        Unlike hard eliminations (discovery, spawn-distance proofs, negative
        fairness weights) these are statistical floors measured on the emg3
        replay corpus (LiveGameAnalysis/AnalyzeGeneralPredictionElimination.py):
        zero truth kills at `fair3 < 0.45` absolute at every emergence phase,
        and at `edBonus < 0.40*max` / `fairEd < 0.35*max` once the enemy has
        >= 8 emergence sources (~21k turns). Below 8 sources sparse evidence
        legitimately leaves the real general far from the recorded sources,
        so the emergence clauses stay gated off. Emergence clauses run on 1v1
        only - FFA history kills truth under them.

        Eliminated tiles land in soft_eliminated_general_tiles_by_player
        rather than being treated as proven: if the candidate set later
        collapses, _check_over_elimination restores them once and disables
        this eliminator for that player for the rest of the game.
        """
        if (player in self.general_soft_elimination_disabled
                or player == self.map.player_index
                or player in self.map.teammates):
            return
        playerObj = self.map.players[player]
        if (playerObj.dead or playerObj.capturedBy is not None
                or self.map.generals[player] is not None):
            return

        # Cheap pre-gate before the O(tiles) candidate build: nothing to do
        # unless fair3 still owes its one static pass or emergence evidence is
        # dense enough for the source-gated clauses (1v1 only).
        sources: set[Tile] = set()
        needsEmgClauses = False
        if len(self.map.players) == 2:
            sources = (
                set(self.uneliminated_emergence_events[player].keys())
                | self.unrecaptured_emergence_events[player])
            needsEmgClauses = len(sources) >= SOFT_GEN_ELIM_MIN_SOURCES
        needsFair3 = (
            self.spawn_fairness_active
            and player not in self._soft_fair3_evaluated)
        if not (needsFair3 or needsEmgClauses):
            return

        validPositions = self.valid_general_positions_by_player[player]
        # Same candidate population the corpus evaluated: undiscovered
        # pathable fog land still flagged as a possible spawn.
        candidates = [
            t for t in self.map.pathable_tiles
            if validPositions[t]
            and not (t.discovered or t.isMountain or t.isNotPathable or t.isCity)]
        if len(candidates) <= SOFT_GEN_ELIM_MIN_CANDIDATES:
            return

        weights = self.spawn_fairness_weights_by_player[player]
        kill: set[Tile] = set()

        # fair3 is static (weights are spawn-structure constants) and the
        # floor is absolute, so one pass per player covers the whole game.
        if needsFair3:
            self._soft_fair3_evaluated.add(player)
            for t in candidates:
                if weights.raw[t.tile_index] ** 3 < SOFT_GEN_ELIM_FAIR3_FLOOR:
                    kill.add(t)

        if needsEmgClauses:
            ourGeneral = self.map.generals[self.map.player_index]
            if ourGeneral is not None:
                # Per-enemy analog of the committed-target path length (the
                # multi-enemy normalization from the replay pipeline): mean
                # distance from our general to this enemy's emergence sources.
                distToUs = self._get_soft_elim_dist_to_us(ourGeneral)
                expectedDist = max(1, round(
                    sum(distToUs.raw[s.tile_index] for s in sources)
                    / len(sources)))
                bonus = self.build_emergence_distance_bonus_matrix(
                    player, expectedDist)
                maxEdB = max(bonus.raw[t.tile_index] for t in candidates)
                if maxEdB > 0:
                    sfActive = self.spawn_fairness_active
                    maxFairEd = (
                        max(
                            bonus.raw[t.tile_index]
                            * weights.raw[t.tile_index] ** 3
                            for t in candidates)
                        if sfActive else 0.0)
                    for t in candidates:
                        edb = bonus.raw[t.tile_index]
                        if edb < SOFT_GEN_ELIM_EDB_REL_FLOOR * maxEdB:
                            kill.add(t)
                        elif (sfActive and maxFairEd > 0
                                and edb * weights.raw[t.tile_index] ** 3
                                < SOFT_GEN_ELIM_FAIRED_REL_FLOOR * maxFairEd):
                            kill.add(t)

        if len(kill) == 0:
            return
        softSet = self.soft_eliminated_general_tiles_by_player[player]
        for t in kill:
            validPositions.raw[t.tile_index] = False
            softSet.add(t)
        logbook.info(
            f'SOFT_GEN_ELIM p{player} t{self.map.turn}: eliminated {len(kill)} '
            f'low-confidence candidates ({len(softSet)} total soft), '
            f'examples {[str(t) for t in list(kill)[:5]]}')

    # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests.test_first25_unpaired_army_loss_is_not_counted_as_player_combat -
    # only exactly paired opposing score losses are player-combat evidence; unpaired losses can be neutral-city spend.
    def _record_first25_player_combat_losses(self) -> None:
        """Accumulate exactly paired player-vs-player army losses through the first-25 spawn window.

        ``Player.score`` is total army, so expected-minus-actual score delta is army destroyed or
        spent that turn. When exactly two opposing players post the same positive loss, that is the
        conservative public-scoreboard signature of a collision between their armies. One-sided or
        multi-player-loss totals are ambiguous (neutral cities, multi-way combat) and are not used
        as hard spawn-geometry evidence.
        """
        if self.map.turn > 50 or self.first25_annihilated_army_last_turn == self.map.turn:
            return
        self.first25_annihilated_army_last_turn = self.map.turn

        lossesByAmount: dict[int, list[int]] = {}
        for player in self.map.players:
            if player.dead:
                continue
            annihilated = player.expectedScoreDelta - player.actualScoreDelta
            if annihilated <= 0:
                continue
            lossesByAmount.setdefault(annihilated, []).append(player.index)

        for annihilated, playerIndexes in lossesByAmount.items():
            if len(playerIndexes) != 2:
                continue
            firstPlayer, secondPlayer = playerIndexes
            if self.map.is_player_on_team_with(firstPlayer, secondPlayer):
                continue
            self.first25_annihilated_army_by_player[firstPlayer] += annihilated
            self.first25_annihilated_army_by_player[secondPlayer] += annihilated

    # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests.test_ffa_turn50_start_limits_all_enemies_and_counts_annihilated_army -
    # the turn-50 start-value proof is land plus army proven annihilated in player combat, capped at the 25-tile maximum.
    def get_first25_effective_tile_count(self, player: Player) -> int:
        """Return the player's first-25 expansion evidence as an effective tile count."""
        return min(
            25,
            player.tileCount + self.first25_annihilated_army_by_player[player.index])

    # distMap used to determine how to move armies under fog
    def scan_movement_and_emergences(
            self,
            lastMove: Move | None,
            turn: int,
            boardAnalysis: BoardAnalyzer
    ):
        self.pathed_fog_emergence_tiles = set()
        self._fog_emergence_players_this_turn.clear()
        self._flipped_by_army_tracker_this_turn = []
        self._boardAnalysis = boardAnalysis
        self.skip_emergence_tile_pathings = set()
        self.lastMove = lastMove
        self.decremented_fog_tiles_this_turn = set()
        self.dropped_fog_tiles_this_turn = set()
        self.fog_back_push_touched_tiles_this_turn = set()
        self.players_with_incorrect_tile_predictions = set()
        for player in self.map.players:
            if self.player_launch_timings[player.index] == 0 and player.tileCount > 1:
                if player.tileCount == 2:
                    self.player_launch_timings[player.index] = self.map.turn - 1
                else:
                    # then this is a unit test or custom map with starting tiles
                    self.player_launch_timings[player.index] = 24

            self._record_initial_expansion_tile_count(player)

        self._record_first25_player_combat_losses()

        if self.map.turn == 50 and not self.map.is_low_cost_city_game:
            with self.perf_timer.begin_move_event(f'limiting player spawns by start value'):
                usTeam = self.map.team_ids_by_player_index[self.general.player]
                for player in self.map.players:
                    # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests.test_ffa_turn50_start_limits_all_enemies_and_counts_annihilated_army -
                    # FFA uses the same per-enemy gate as 1v1. Combat-annihilated army counts toward the 25-tile
                    # proof because that army was generated and committed during the same first-25 expansion window.
                    effectiveTileCount = self.get_first25_effective_tile_count(player)
                    if player.team != usTeam and effectiveTileCount >= 22 and player.cityCount < 2:
                        # Then they can't have spawned at any tile with only one liberty.
                        self.limit_player_spawn_by_good_start(player)

        with self.perf_timer.begin_move_event('ArmyTracker neutral discovery'):
            self._pre_army_track_handle_flipped_tiles()

        with self.perf_timer.begin_move_event('ArmyTracker city rescan'):
            self.rescan_city_information()

        self.player_targets = self.map.players[self.map.player_index].cities.copy()
        self.player_targets.append(self.map.generals[self.map.player_index])
        for teammate in self.map.teammates:
            teamPlayer = self.map.players[teammate]
            self.player_targets.extend(teamPlayer.cities)
            self.player_targets.append(teamPlayer.general)

        fogDebugArmiesNearThreat = [
            army for army in self.armies.values()
            if army.tile is not None
        ]
        if self.log_debug:
            logbook.info(
                f'ARMY_TRACKER_SCAN_ENTRY turn={turn} lastTurn={self.lastTurn} armyCount={len(self.armies)} '
                f'fogArmiesNearThreat={[f"{army.tile}:{army.value}/lm{army.last_moved_turn}/ls{army.last_seen_turn}/vis{army.tile.visible}" for army in fogDebugArmiesNearThreat]}')

        advancedTurn = False
        if turn > self.lastTurn:
            advancedTurn = True
            if self.lastTurn == -1:
                logbook.info('armyTracker last turn wasnt set, exclusively scanning for new armies to avoid pushing fog tiles around on the turn the map was loaded up')
                self.lastTurn = turn
                self.find_new_armies()
                # Tests/test_Expansion.py::ExpansionTests.test_should_expand_while_enemy_stack_sweeps_and_thrusts:
                # The early return above skips the seen_player_lookup update below, so imported
                # continuation maps (which load mid-game with enemy tiles already visible) evaluated
                # the first turn's decisions as though the enemy had never been seen, causing
                # _get_furthest_apart_3_enemy_general_locations to inject 3 spread-out general
                # candidates instead of the emergence-narrowed set the live game had. That wildly
                # inflated quick-kill additionalKillDist/cutoffKillArmy and made the sim reject kill
                # races the live bot accepted. In real games this is a no-op: on the first scan no
                # enemy owns visible tiles yet anyway.
                for player in self.map.players:
                    if len(player.tiles) > 0:
                        self.seen_player_lookup[player.index] = True
                return

            self.lastTurn = turn
            self.player_moves_this_turn: typing.Set[int] = set()
        else:
            logbook.info(
                f'ARMY_TRACKER_SCAN_BAIL turn={turn} lastTurn={self.lastTurn} armyCount={len(self.armies)} '
                f'fogArmiesNearThreat={[f"{army.tile}:{army.value}/lm{army.last_moved_turn}/ls{army.last_seen_turn}/vis{army.tile.visible}" for army in fogDebugArmiesNearThreat]}')
            logbook.info(f'army tracker scan ran twice this turn {turn}...? Bailing?')
            return

        # if we have perfect info about a players general / cities, we don't need to track emergence, clear the emergence map
        for player in self.map.players:
            if player.team == self.map.friendly_team:
                continue
            if self.has_perfect_information_of_player_cities_and_general(player.index):
                logbook.info(f'Resetting p{player.index} emergences because we have perfect info at the moment.')
                self._reset_player_emergences(player.index)

        self.fogPaths = []
        self._rejected_fog_source_generals.clear()
        self._unresolved_fog_land_directions.clear()

        # Tests: Tests/test_GeneralTrade.py - a general trade is an atomic
        # ownership swap of both players' land, not a sequence of moves; the
        # mass flip events must not feed the movement/flip inference machinery
        # for the two traded players, but unrelated players' real moves/flips
        # this turn still process normally (handle_general_trade already
        # rebuilt the traded pair's tracked state).
        # Tests: Tests/test_FfaGeneralTrade.py - filter against the union of
        # ALL traded pairs this turn, not just the compat first
        tradedPlayers = self.map.traded_players_this_turn
        if tradedPlayers:
            self._flipped_tiles = {
                tile for tile in self._flipped_tiles
                if tile.delta.oldOwner not in tradedPlayers and tile.delta.newOwner not in tradedPlayers}

        with self.perf_timer.begin_move_event('ArmyTracker army movement'):
            # swap-direction unexplained deltas were already normalized to 0 by
            # the map's trade repair, so only real unrelated moves enter here
            self.track_army_movement()

        with self.perf_timer.begin_move_event('ArmyTracker non-neutral flipped tiles'):
            self._post_army_track_handle_flipped_tiles()
        self._flipped_tiles.clear()

        with self.perf_timer.begin_move_event('ArmyTracker find new armies'):
            self.find_new_armies()

        with self.perf_timer.begin_move_event('ArmyTracker fog movement / increment'):
            if advancedTurn:
                fogArmiesPreMove = [army for army in self.armies.values() if not army.tile.visible]
                fogArmiesNearThreatPreMove = fogArmiesPreMove
                if self.log_debug:
                    logbook.info(
                        f'ARMY_TRACKER_FOG_MOVE_STAGE turn={self.map.turn} advancedTurn={advancedTurn} '
                        f'fogArmyCount={len(fogArmiesPreMove)} '
                        f'nearThreat={[f"{army.tile}:{army.value}/lm{army.last_moved_turn}/ls{army.last_seen_turn}/ep{len(army.expectedPaths)}/ent{army.entangledValue}" for army in fogArmiesNearThreatPreMove]}')
                self.move_fogged_army_paths()
                self.increment_fogged_armies()

        for army in self.armies.values():
            if army.tile.visible:
                # logbook.info(f'updating {army}  last seen turn to {self.map.turn}')
                army.last_seen_turn = self.map.turn

        for player in self.map.players:
            if len(player.tiles) > 0:
                self.seen_player_lookup[player.index] = True

        for player in self.map.players:
            general = self.map.generals[player.index]
            if general and general.player != player.index and general.isGeneral:
                self.map.generals[player.index] = None
                general.isGeneral = False
                logbook.info(f'   RESET BAD GENERAL {general}')

    def limit_player_spawn_by_good_start(self, player: Player, debugTile: Tile | None = None) -> None:
        """Eliminate spawn candidates incompatible with the player's first-25 expansion evidence."""
        if player.cityCount > 1:
            return
        if player.tileCount > 25:
            return
        if player.score > 52:
            return

        depthCheck = 15
        # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests.test_ffa_turn50_start_limits_all_enemies_and_counts_annihilated_army -
        # land that was lost after paired player-combat annihilation still proves the start supported the expansion;
        # do not let the final visible tileCount alone relax the waste budget.
        effectiveTileCount = self.get_first25_effective_tile_count(player)
        realWastesAllowed = (25 - effectiveTileCount) * 2
        pIdx = player.index

        tilesWithBarely = []
        tilesCouldntGetBetter = []
        biggestNegative = 0

        for tile in self.map.get_all_tiles():
            if not self.valid_general_positions_by_player[pIdx].raw[tile.tile_index]:
                continue

            wastesAllowed = realWastesAllowed

            foundByRange = [0] * (depthCheck + 1)

            def foreachFunc(t: Tile, d: int):
                if t.visible and t.player != player.index and t not in self.tiles_ever_owned_by_player[player.index]:
                    return True
                foundByRange[d] += 1

            SearchUtils.breadth_first_foreach_dist_fast_no_neut_cities(
                self.map,
                [tile],
                maxDepth=depthCheck,
                foreachFunc=foreachFunc,
            )

            # if isPerfect:
            #     numValid = len(list(tile.movableNoObstacles))
            #     if numValid == 1:
            #         self.valid_general_positions_by_player[pIdx].raw[tile.tile_index] = False
            #         for mv in tile.movableNoObstacles:
            #             if self.valid_general_positions_by_player[pIdx].raw[mv.tile_index]:
            #                 numValid = len(list(mv.movableNoObstacles))
            #                 if numValid <= 2:
            #                     self.valid_general_positions_by_player[pIdx].raw[mv.tile_index] = False

            isDebugTile = debugTile and debugTile.coords == tile.coords
            if isDebugTile:
                pass

            avail = wastesAllowed
            minValid = [1, 1, 4, 7, 10, 13, 15, 17, 19, 20, 21, 22, 23, 24, 24, 24]  # ethryns lower bound for arbitrary graphs (assumes infinite tiles at range 2 are available) -- tweaked to be -1 since counting general
            minValid = [1, 2, 5, 8, 11, 13, 16, 17, 19, 20, 21, 22, 23, 24, 24, 24]  # mine empirical
            minValid = [1, 2, 5, 8, 10, 13, 15, 17, 19, 20, 21, 22, 23, 24, 24, 24]  # with range 4 and range 6 adjusted downwards due to ethryn_hack_4_10__rx07Ek732.txtmap and ethryn_hack_6_15__rx07Ek732.txtmap counter-examples
            elimmed = False

            exactlyMets = 0
            barelyMets = 0
            for i in range(1, depthCheck + 1):
                avail += foundByRange[i]
                cutoff = minValid[i]
                if cutoff > avail:
                    if isDebugTile:
                        logbook.info(f'elimmed {tile} based on {i} min {cutoff} vs found {avail}')
                    elimmed = True
                    self.valid_general_positions_by_player[pIdx].raw[tile.tile_index] = False
                else:
                    if cutoff == avail and i > 2:
                        exactlyMets += 1
                    if cutoff > avail - 4:
                        barelyMets += 1
                    if isDebugTile:
                        logbook.info(f'legal   {tile} based on {i} min {cutoff} vs found {avail}')
            if isDebugTile:
                logbook.info(f'exactlyMets {exactlyMets}, barelyMets {barelyMets}')

            if elimmed:
                continue

            tilesWithBarely.append((exactlyMets, barelyMets, tile))
            if effectiveTileCount < 25:
                self.emergenceLocationMap[player.index].raw[tile.tile_index] += min(1.5, barelyMets / 2)

            exactPenalty = min(2, exactlyMets / 2)
            if exactPenalty > biggestNegative:
                biggestNegative = exactPenalty
            self.emergenceLocationMap[player.index].raw[tile.tile_index] -= exactPenalty

            if wastesAllowed > 0:
                wastesAllowed -= 2

                avail = wastesAllowed
                for i in range(1, depthCheck + 1):
                    avail += foundByRange[i]
                    cutoff = minValid[i]
                    if cutoff > avail:
                        if isDebugTile:
                            logbook.info(f'r2 elimmed {tile} based on {i} min {cutoff} vs found {avail}')
                        elimmed = True
                    else:
                        if isDebugTile:
                            logbook.info(f'r2 legal   {tile} based on {i} min {cutoff} vs found {avail}')

                if isDebugTile:
                    logbook.info(f'POST better check, elimmed waste {wastesAllowed}: {elimmed}')

                if elimmed:
                    tilesCouldntGetBetter.append(tile)

        # if player.tileCount > 22 and player.tileCount < 25:

        for tile in self.map.pathable_tiles:
            if not self.valid_general_positions_by_player[pIdx].raw[tile.tile_index]:
                continue
            self.emergenceLocationMap[player.index].raw[tile.tile_index] += biggestNegative

        if tilesCouldntGetBetter:
            for tile in tilesCouldntGetBetter:
                self.emergenceLocationMap[player.index].raw[tile.tile_index] += 3


    def _record_initial_expansion_tile_count(self, player: Player) -> bool:
        """Record the tile count at a player's first real-city capture and apply its spawn bound.

        Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
        cityCount includes the general, so the 1 -> 2 transition is the first
        real city capture. That is also the first moment the player could have
        expanded THROUGH a city; every tile owned then had to fit in the
        pre-city connected pocket reachable from their spawn.
        """
        if self.map.is_player_on_team_with(self.map.player_index, player.index):
            return False
        if self.initial_expansion_tile_counts[player.index] != 0:
            return False
        if not (player.lastCityCount < 2 <= player.cityCount):
            return False

        self.initial_expansion_tile_counts[player.index] = player.tileCount
        self.initial_expansion_tile_count_turns[player.index] = self.map.turn
        self.limit_player_spawn_by_initial_expansion(player)
        return True

    def _can_be_initial_expansion_land(self, player: int, tile: Tile, everOwned: set[Tile]) -> bool:
        """Return whether tile could have belonged to player's pre-first-city expansion pocket.

        Before owning a real city the player cannot path through neutral cities or
        mountains. A tile last observed neutral at or after the first-city turn is
        hard negative evidence because neutral ownership can never be restored once
        any player has taken a tile. A tile merely scouted neutral BEFORE that turn
        is not evidence: the player may have captured it afterwards while it was in
        fog, so treating terrain discovery as permanent neutral ownership would make
        this hard elimination unsound.
        """
        if tile.isNotPathable or tile.isMountain or tile.isCity:
            return False
        if tile in everOwned:
            return True
        if tile.player >= 0:
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
            # currently player-owned land is NOT proof the expansion never owned it
            # at the first-city turn; it may have been captured since then. Counting
            # it is deliberately conservative (it can only weaken, never cause, a
            # false hard elimination).
            return True
        initialExpansionTurn = self.initial_expansion_tile_count_turns[player]
        if tile.player == -1 and tile.lastSeen >= initialExpansionTurn and tile.lastSeen != -1:
            return False
        return True

    def _count_initial_expansion_reachable_tiles(self, player: int, spawn: Tile) -> int:
        """Count the hidden connected tiles available to a hypothetical spawn before city passage."""
        everOwned = self.tiles_ever_owned_by_player[player]
        visited: set[Tile] = {spawn}
        queue: deque[Tile] = deque([spawn])
        count = 0
        adjacentPossibleFirstCity = False
        while len(queue) > 0:
            tile = queue.popleft()
            count += 1
            for neighbor in tile.movable:
                if neighbor.isUndiscoveredObstacle or (neighbor.isCity and neighbor.player >= 0):
                    adjacentPossibleFirstCity = True
                if neighbor in visited:
                    continue
                if not self._can_be_initial_expansion_land(player, neighbor, everOwned):
                    continue
                visited.add(neighbor)
                queue.append(neighbor)
        # At the first-city transition exactly one adjacent city or fog obstacle
        # could have been the city just captured, but the player cannot already
        # have expanded through it. Count that one possible leaf so this remains
        # a conservative upper bound rather than a false hard elimination.
        if adjacentPossibleFirstCity:
            count += 1
        return count

    def limit_player_spawn_by_initial_expansion(self, player: Player) -> None:
        """Eliminate spawns whose pre-city hidden pocket cannot hold the player's observed tile count.

        Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center -
        teal owned 43 tiles when his first real city appeared on t133, so the tiny
        mountain/vision-walled top-left pockets around (4,1) and (3,4) are impossible
        spawns even though the first emergence happens next to them much later.
        """
        requiredTiles = self.initial_expansion_tile_counts[player.index]
        if requiredTiles <= 1:
            return

        validPositions = self.valid_general_positions_by_player[player.index]
        spawnTiles = self.map.valid_spawns
        if spawnTiles is None:
            spawnTiles = self.map.pathable_tiles

        eliminated: list[Tile] = []
        for spawn in spawnTiles:
            if not validPositions.raw[spawn.tile_index]:
                continue
            capacity = self._count_initial_expansion_reachable_tiles(player.index, spawn)
            if capacity < requiredTiles:
                validPositions.raw[spawn.tile_index] = False
                eliminated.append(spawn)

        if len(eliminated) > 0:
            logbook.info(
                f'INITIAL_EXPANSION_ELIM p{player.index} required={requiredTiles} '
                f'turn={self.initial_expansion_tile_count_turns[player.index]} '
                f'eliminated={len(eliminated)} examples={[str(t) for t in eliminated[:8]]}')

    def clear_temp_fog_predictions_for_pending_rebuilds(self) -> None:
        """
        Drop isTempFogPrediction land for every player whose fog prediction is about
        to fully rebuild this turn, BEFORE any player's fill runs.

        Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals:
        with per-player FFA placement seeds, an earlier player's fill must not see a
        later player's STALE temp blob (anchored to that player's previous seed) as
        still-owned land; clearing the whole pending-rebuild set up front lets each
        fill see a clean neutral board and re-derive ownership from the new seeds.
        Real tracked fog armies, cities, generals, and discovered tiles are kept -
        the same keep-filter _build_fog_prediction_internal applies.
        """
        if self.map.turn < 26:
            return
        # Tests/test_FfaGeneralPlacement.py::FfaGeneralPlacementTests.test_clear_temp_fog_gated_to_original_ffa:
        # this pre-clear exists so per-player FFA placement seeds are not contaminated
        # by stale temp blobs; on 1v1/2v2 the legacy single-seed flow must keep its
        # existing temp-guess behavior untouched.
        if not FfaGeneralPlacement.is_original_ffa(self.map):
            return
        for player in self.map.players:
            if self.map.is_player_on_team_with(self.map.player_index, player.index):
                continue
            willRebuild = (
                self.should_recalc_fog_land_by_player[player.index]
                or len(player.tiles) == 0)
            if not willRebuild:
                continue
            for tile in list(player.tiles):
                if (tile.isTempFogPrediction and not tile.discovered
                        and tile not in self.armies and not tile.isGeneral and not tile.isCity):
                    self.map.reset_wrong_undiscovered_fog_guess(tile)
                    player.tiles.remove(tile)

    def _redistribute_unresolved_fog_land(self, player: int) -> None:
        """Swap speculative fog army values without changing the land histogram."""
        maxVisibleTrailArmy = 2 if self.map.cycleTurn <= 5 else 1
        for emerged, anchor in self._unresolved_fog_land_directions.items():
            if emerged.player != player:
                continue
            dx, dy = anchor.x - emerged.x, anchor.y - emerged.y

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_route_fog_army_through_newly_visible_non_one
            # Flood from the reveal, not a geometric half-plane. A visible tile only
            # connects the spent fog if it just appeared with a valid trail residue.
            connected = {emerged}
            seen = {emerged}
            frontier = deque([(emerged, 0)])
            donors: list[Tile] = []
            while frontier:
                tile, dist = frontier.popleft()
                if tile != emerged:
                    if tile.player != player or tile.isNotPathable or tile.isCity or tile.isGeneral:
                        continue
                    if tile.visible and (not tile.delta.gainedSight or not 1 <= tile.army <= maxVisibleTrailArmy):
                        continue
                    connected.add(tile)
                    if (not tile.visible and not tile.discovered and tile.isTempFogPrediction
                            and tile.army > 1 and tile not in self.armies):
                        donors.append(tile)
                if dist >= 5:
                    continue
                for adj in tile.movable:
                    if adj not in seen:
                        seen.add(adj)
                        frontier.append((adj, dist + 1))

            if not donors:
                continue
            recipients = sorted({
                t for t in self.map.players[player].tiles
                if t.player == player and not t.visible and t.army == 1 and not t.isNotPathable
                and not t.isCity and not t.isGeneral and t not in self.armies and t not in connected
                and (t.x - emerged.x) * dx + (t.y - emerged.y) * dy <= 0
            }, key=lambda t: (not t.isTempFogPrediction, abs(t.x - emerged.x) + abs(t.y - emerged.y), t.tile_index))
            # Previously seen but now fogged, untracked ones can also absorb the
            # displaced guess. Never count visible land or move a tracked army.
            for donor, recipient in zip(donors, recipients):
                donor.army, recipient.army = recipient.army, donor.army
            if recipients and self.opponent_tracker is not None and self.opponent_tracker.view_info is not None:
                self.opponent_tracker.view_info.add_info_line('Fog source fallback: nearby land to 1s')

    def update_fog_prediction(
            self,
            playerIndex: int,
            playersExpectedFogTileCounts: typing.Dict[int, int],
            predictedGeneralLocation: Tile | None,
            force: bool = False
    ):
        # TODO really, only REBUILD when player.index in self.players_with_incorrect_tile_predictions
        # Otherwise, just add or subtract one fog tile to match.
        player = self.map.players[playerIndex]
        if self.map.is_player_on_team_with(self.map.player_index, player.index):
            return

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_drain_general_when_fog_city_budget_cannot_cover_it
        # OpponentTracker has now accounted for the reveals. A route is not proof of departure,
        # but the general cannot hold more raw army than the entire remaining fog-city pool.
        general = player.general
        if (self.opponent_tracker is not None and general is not None and general.isGeneral
                and general.player == playerIndex and not general.visible and general.army > 1
                and (self.fogPaths or general in self._rejected_fog_source_generals)):
            fogStats = self.opponent_tracker.get_current_cycle_stats_by_player(playerIndex)
            if (fogStats is not None and general.army > fogStats.approximate_fog_city_army
                    and (general in self._rejected_fog_source_generals or any(
                            path.tail.tile.player == playerIndex and path.tail.tile.visible
                            and path.tail.tile.delta.gainedSight and general in path.tileList
                            for path in self.fogPaths))):
                generalArmy = self.armies.pop(general, None)
                if generalArmy is not None:
                    self.scrap_army(generalArmy, scrapEntangled=False)
                general.army = 1 + int(self.map.is_army_bonus_turn) + int(self.map.is_city_bonus_turn)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_bleed_fog_land_through_mountains_or_churn:
        # Temp fog predictions were never revalidated once placed, so predictions filled under an
        # older seed/vision landscape persisted forever, even when every path to them from the
        # player's evidence crosses mountains/undiscovered obstacles or terrain now visible and
        # known not to belong to them (e.g. the sealed mountain pocket at 12,6/13,6 in the fixture).
        # The fill itself can never path through walls (build_distance_map_matrix_with_skip does
        # not expand obstacles/banned tiles), so any prediction that is unreachable in that same
        # seed-anchored distance map is illegitimate unless wall-break emergence evidence puts the
        # player's land on the far side of a wall. Drop those here so the incremental fill below
        # replaces them with reachable border tiles instead of the impossible prediction lingering
        # indefinitely.
        tempPredictionsToValidate = [t for t in player.tiles if t.isTempFogPrediction and not t.visible and t not in self.armies]
        prunedStalePredictions = False
        hasEvidenceAnchors = (
            len(self.uneliminated_emergence_events[playerIndex]) > 0
            or len(self.unrecaptured_emergence_events[playerIndex]) > 0
            or len(self.discovered_enemy_land_connector_tiles[playerIndex]) > 0
            or len(self.tiles_ever_owned_by_player[playerIndex]) > 0
            or any(evidence.weight() > 0.0 for evidence in self.ffa_general_land_evidence[playerIndex].values()))
        if len(tempPredictionsToValidate) > 0 and not hasEvidenceAnchors and predictedGeneralLocation is not None:
            # the same wall semantics the incremental fill below uses: only currently-visible
            # confirmed tiles (and inherently non-pathable mountains/undiscovered obstacles)
            # wall off the enemy's connectivity; fogged discoveredAsNeutral tiles stay traversable
            # because the enemy may legitimately have recaptured them since we saw them.
            wallTiles = set()
            for t in self.map.get_all_tiles():
                if t.visible and t.player != playerIndex:
                    wallTiles.add(t)
            reachabilityDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, [predictedGeneralLocation], skipTiles=wallTiles)
            for stalePrediction in tempPredictionsToValidate:
                if reachabilityDistMap.raw[stalePrediction.tile_index] >= 1000:
                    self.reset_temp_tile_marked(stalePrediction)
                    player.tiles.remove(stalePrediction)
                    prunedStalePredictions = True

        if not prunedStalePredictions and player.tileDelta == 0 and player.index not in self.players_with_incorrect_tile_predictions and not force and not self.should_recalc_fog_land_by_player[player.index] and len(self.map.players[playerIndex].tiles) != 0:
            return

        if self.should_recalc_fog_land_by_player[player.index] or len(self.map.players[playerIndex].tiles) == 0:
            if self.map.turn < 26:
                return
            self._build_fog_prediction_internal(player.index, playersExpectedFogTileCounts, predictedGeneralLocation)
            self.should_recalc_fog_land_by_player[player.index] = False
        else:
            self._inc_slash_dec_fog_prediction_to_get_player_tile_count_right(player.index, playersExpectedFogTileCounts, predictedGeneralLocation)

        self._redistribute_unresolved_fog_land(playerIndex)

    def increment_fogged_armies(self):
        if not self.map.is_army_bonus_turn:
            return

        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'FOG DEBUG: Incrementing fogged armies for army bonus turn')
            fogArmies = [a for a in self.armies.values() if not a.tile.visible]
            logbook.info(f'FOG DEBUG: Found {len(fogArmies)} fog armies to increment')

        for army in list(self.armies.values()):
            if army.tile.visible:
                continue

            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
            # unclaimed entangled branches have no materialized tile value to compare against. A stationary
            # hypothesis still grows on the bonus turn, but a branch that just moved already carries the
            # post-move/post-bonus movable value and must not be incremented a second time.
            if not army.claimsFogTile:
                if army.last_moved_turn < self.map.turn - 1:
                    army.value += 1
                continue

            if army.tile.army > army.value + 1 > army.tile.army - 2:
                if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'FOG DEBUG: Incrementing army {str(army)} from {army.value} to {army.value + 1}')
                army.value += 1
            else:
                if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'FOG DEBUG: NOT incrementing army {str(army)} - army.tile.army={army.tile.army}, army.value={army.value}')

    def move_fogged_army_paths(self):
        armyVals = list(a for a in self.armies.values() if not a.tile.visible)
        fogArmiesNearThreat = armyVals
        if self.log_debug:
            logbook.info(
                f'FOG_PATH_TRACE_INVENTORY turn={self.map.turn} fogArmyCount={len(armyVals)} '
                f'nearThreat={[f"{army.tile}:{army.value}/lm{army.last_moved_turn}/ls{army.last_seen_turn}/ep{len(army.expectedPaths)}/ent{army.entangledValue}/player{army.player}" for army in fogArmiesNearThreat]}')
        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f"FOG DEBUG: Starting move_fogged_army_paths with {len(armyVals)} fog armies")
        for army in armyVals:
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_TRACE_CANDIDATE turn={self.map.turn} army={army} tile={army.tile} '
                    f'value={army.value} tileArmy={army.tile.army} visible={army.tile.visible} '
                    f'player={army.player} isFriendly={army.player == self.map.player_index or army.player in self.map.teammates} '
                    f'playerMovedThisTurn={army.player in self.player_moves_this_turn} '
                    f'lastMoved={army.last_moved_turn} lastSeen={army.last_seen_turn} '
                    f'expectedPathCount={len(army.expectedPaths)} entangledValue={army.entangledValue}')
            if army.player == self.map.player_index or army.player in self.map.teammates:
                self.scrap_army(army, scrapEntangled=False)
                continue
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_TRACE_BEGIN turn={self.map.turn} army={army} tile={army.tile} '
                    f'value={army.value} tileArmy={army.tile.army} lastMoved={army.last_moved_turn} '
                    f'lastSeen={army.last_seen_turn} playerMovedThisTurn={army.player in self.player_moves_this_turn} '
                    f'expectedPathCount={len(army.expectedPaths)} entangledValue={army.entangledValue}')
            if army.last_moved_turn == self.map.turn - 1:
                if self.log_debug:
                    logbook.info(
                        f'FOG_PATH_TRACE_SKIP_ALREADY_MOVED turn={self.map.turn} army={army} tile={army.tile} '
                        f'valueBefore={army.value} tileArmy={army.tile.army} lastMoved={army.last_moved_turn} '
                        f'expectedPaths={[str(path) for path in army.expectedPaths]}')
                if self.log_debug:
                    logbook.info(f'FOG_PATH_SKIP_ALREADY_MOVED turn={self.map.turn} army={army} tileArmy={army.tile.army} entangledValue={army.entangledValue}')
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog covers a same-turn fog back-pushed entangled hypothesis whose tile is later contradicted by a low visible/discovered value. Do not turn that hypothesis into a real low-value phantom army; discard just that contradicted branch and let the remaining entangled alternatives survive.
                if army.claimsFogTile:
                    if army.entangledValue is not None and army.tile.army < max(1, int(army.entangledValue * 0.8)):
                        self.scrap_army(army, scrapEntangled=False)
                        continue
                    # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
                    # only canonical branches may resynchronize from tile.army. Non-canonical entangled
                    # alternatives deliberately sit on unclaimed neutral-looking tiles, so tile.army==0 is
                    # absence of materialization rather than evidence contradicting the internal hypothesis.
                    army.value = army.tile.army - 1
                continue
            if army.player in self.player_moves_this_turn:
                if self.log_debug:
                    logbook.info(
                        f'FOG_PATH_TRACE_SKIP_PLAYER_MOVED turn={self.map.turn} army={army} tile={army.tile} '
                        f'player={army.player} playersMoved={sorted(self.player_moves_this_turn)}')
                if self.log_debug:
                    logbook.info(f'FOG_PATH_SKIP_PLAYER_MOVED turn={self.map.turn} army={army} player={army.player}')
                continue

            if not army.visible and army.last_seen_turn < self.map.turn - 10 and (army.tile.isCity or army.tile.isGeneral):
                logbook.info(f'skipping army {army} as it hasnt moved and is on a city/gen')
                continue

            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_PROCESS turn={self.map.turn} army={army} tile={army.tile} '
                    f'tileArmy={army.tile.army} value={army.value} entangledValue={army.entangledValue} '
                    f'entangled={[str(entangled) for entangled in army.entangledArmies]} '
                    f'paths={[str(path) for path in army.expectedPaths]}')

            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Processing fog army {str(army)} at {army.tile} with value {army.value}')
                logbook.info(f'FOG DEBUG: Army {str(army)} has {len(army.expectedPaths)} expected paths')

            origTile = army.tile
            origTileArmy = army.tile.army

            anyNextVisible = False
            fogPathNexts = {}
            for path in army.expectedPaths:
                if (path is None
                        or path.start is None
                        or path.start.next is None
                        or path.start.next.tile is None
                ):
                    continue
                nextTile = path.start.next.tile
                if nextTile.visible:
                    anyNextVisible = True
                    # can't move out of fog, so will leave tile there
                    nextTile = path.start.tile

                try:
                    nextPaths = fogPathNexts[nextTile]
                except KeyError:
                    nextPaths = []
                    fogPathNexts[nextTile] = nextPaths
                nextPaths.append(path)

            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Army {str(army)} fogPathNexts: {[(str(tile), len(paths)) for tile, paths in fogPathNexts.items()]}')

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_predict_fog_army_before_visible_path_endpoint
            # covers a fog army whose expected paths include visible tiles later in the path (e.g. paths
            # ending in our territory): filtering on ANY visible tile deleted every path and froze the
            # army at 7,11 instead of advancing the safe fog prefix to 7,10. A single tracked army only
            # rejects a path whose IMMEDIATE next step is visible; it still halts at the visibility
            # boundary on a later turn via the immediate-next-visible handling below and
            # _move_fogged_army_along_path. Entangled armies (split hypotheses) keep the old
            # any-visible-tile filter: Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog
            # and test_should_collide_entangled_and_de_entangle_multiple_armies_correctly cover stale
            # paths on entangled alternatives where a later visible tile invalidates the whole path.
            pathsBeforeFilter = army.expectedPaths
            keptPaths: list[Path] = []
            droppedVisiblePaths: list[Path] = []
            for path in pathsBeforeFilter:
                if path is None:
                    continue
                if army.entangledValue is not None:
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_intercept_army_that_enters_fog__army_tracker_not_predicting_fog_moves
                    # covers the over-aggressive old drop: every candidate route toward our
                    # territory eventually crosses our vision boundary, so dropping on ANY
                    # visible tile killed all four paths of an entangled pair and froze the
                    # real stack two tiles behind truth. A path is only contradicted for a
                    # split alternative where it passes a visible tile BEFORE the army's own
                    # position on it - the army would already have been seen walking there.
                    # Visible tiles the path only reaches AFTER the army's position just bound
                    # how far it can still go; the immediate-next-visible check below and
                    # _move_fogged_army_along_path handle those when the army catches up.
                    # Paths that no longer contain the army's tile are unrelated leftovers
                    # and keep the old whole-path drop.
                    # test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog
                    # and test_should_collide_entangled_and_de_entangle_multiple_armies_correctly
                    # still cover the stale-drop cases that remain.
                    armyPathIndex = -1
                    for i in range(len(path.tileList)):
                        if path.tileList[i] == army.tile:
                            armyPathIndex = i
                            break
                    if armyPathIndex == -1:
                        if any(tile.visible for tile in path.tileList):
                            droppedVisiblePaths.append(path)
                            continue
                    else:
                        if any(tile.visible for tile in path.tileList[:armyPathIndex]):
                            droppedVisiblePaths.append(path)
                            continue
                        if (path.start is not None
                                and path.start.next is not None
                                and path.start.next.tile is not None
                                and path.start.next.tile.visible):
                            droppedVisiblePaths.append(path)
                            continue
                elif (path.start is not None
                        and path.start.next is not None
                        and path.start.next.tile is not None
                        and path.start.next.tile.visible):
                    droppedVisiblePaths.append(path)
                    continue
                keptPaths.append(path)
            army.expectedPaths = keptPaths
            if self.log_debug and len(army.expectedPaths) != len(pathsBeforeFilter):
                logbook.info(
                    f'FOG_PATH_TRACE_FILTER_VISIBLE turn={self.map.turn} army={army} tile={army.tile} '
                    f'pathsBefore={len(pathsBeforeFilter)} pathsAfter={len(army.expectedPaths)} '
                    f'droppedVisiblePaths={[str(path) for path in droppedVisiblePaths]}')
            # Rebuild fogPathNexts after filtering
            fogPathNexts = {}
            for path in army.expectedPaths:
                if (path is None
                        or path.start is None
                        or path.start.next is None
                        or path.start.next.tile is None
                ):
                    continue
                nextTile = path.start.next.tile
                if nextTile.visible:
                    anyNextVisible = True
                    # can't move out of fog, so will leave tile there
                    nextTile = path.start.tile

                try:
                    nextPaths = fogPathNexts[nextTile]
                except KeyError:
                    nextPaths = []
                    fogPathNexts[nextTile] = nextPaths
                nextPaths.append(path)

            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_leave_nonentangled_city_army_after_fog_split
            # covers a fog hypothesis that split onto 5,8 and 5,10 while its visible-next
            # "stay" paths were dropped by the visible-path filter above. Stepping onto a
            # visible tile would have been observed, so a dropped immediate-next-visible
            # path still encodes the "army stayed" hypothesis: re-add those drops as a
            # stay-branch on origTile so the split keeps an ENTANGLED clone there. Without
            # the stay-branch the origTile.army restore below resurrected the pre-split 56
            # on the emptied city at 5,9 as a bare tile value with no tracker, and a later
            # get_or_create_army_at minted a duplicate NON-entangled army next to the
            # entangled alternatives, multiplying predicted armies in the fog.
            for droppedPath in droppedVisiblePaths:
                if (droppedPath.start is not None
                        and droppedPath.start.next is not None
                        and droppedPath.start.next.tile is not None
                        and droppedPath.start.next.tile.visible
                        and droppedPath.start.tile == origTile):
                    nextPaths = fogPathNexts.get(origTile, [])
                    nextPaths.append(droppedPath)
                    fogPathNexts[origTile] = nextPaths

            anySplitPathTouchesVisibleAfterArmy = False
            for path in army.expectedPaths:
                if path is None:
                    continue
                sawArmyTile = False
                for pathTile in path.tileList:
                    if pathTile == army.tile:
                        sawArmyTile = True
                        continue
                    if sawArmyTile and pathTile.visible:
                        anySplitPathTouchesVisibleAfterArmy = True
                        break
                if anySplitPathTouchesVisibleAfterArmy:
                    break
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_TRACE_SPLIT_CHECK turn={self.map.turn} army={army} tile={army.tile} '
                    f'nexts={[(str(tile), len(paths)) for tile, paths in fogPathNexts.items()]} '
                    f'anyNextVisible={anyNextVisible} anySplitPathTouchesVisibleAfterArmy={anySplitPathTouchesVisibleAfterArmy} '
                    f'entangledValue={army.entangledValue}')
            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_intercept_army_that_enters_fog__army_tracker_not_predicting_fog_moves
            # covers the old `continue` that lived here: it skipped ALL processing - not just
            # the split - whenever an entangled army had multiple nexts and any surviving path
            # reached a visible tile after the army's position. Under the old whole-path
            # visible filter survivors could never contain visible tiles, so the gate was dead
            # code; once the filter was fixed to only drop stale paths, every entangled branch
            # heading toward our territory froze in place while the real stack marched on.
            # The hypothesis still has to advance - the normal split below keeps mutually
            # exclusive alternatives entangled, and entangled-tolerance plus vision resolution
            # prunes the dead forks.
            if len(fogPathNexts) > 1:
                if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'FOG DEBUG: SPLITTING army {str(army)} into {len(fogPathNexts)} paths')
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_collide_entangled_and_de_entangle_multiple_armies_correctly covers a small residual fog army created by resolving entanglement, then immediately split across speculative paths. Record the pre-split tile value once so every split clone reverts the original tile to the residual value instead of later clones recording the already-cleared value.
                army.record_fog_tile_revert(army.tile)
                self.armies.pop(army.tile, None)

                nextArmies = army.get_split_for_fog(list(fogPathNexts.keys()))

                for nextTile, paths in fogPathNexts.items():
                    nextArmy = nextArmies.pop()
                    nextArmy.expectedPaths = []

                    if nextTile == origTile:
                        for path in paths:
                            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                                logbook.info(f'for army {str(nextArmy)} ignoring SPLIT fog path move into visible: {str(path)}')
                            nextArmy.include_path(path)

                        if not nextArmy.scrapped:
                            self.armies[nextArmy.tile] = nextArmy

                        continue
                    for path in paths:
                        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog covers a split clone that collides with an entangled sibling and is scrapped. Do not continue applying more expected paths to that scrapped clone, or a later visible-path stop can erase the tile value and cause a replacement phantom army to be created.
                        if nextArmy.scrapped:
                            if self.log_debug:
                                logbook.info(
                                    f'FOG_SPLIT_BREAK_PRE_SCRAPPED turn={self.map.turn} army={nextArmy} '
                                    f'path={path} tile={nextArmy.tile} value={nextArmy.value}')
                            break
                        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog covers an entangled split where a clone has already been moved/collided by a previous path. Do not apply a stale split path whose first fog step no longer matches this clone's assigned next tile, or the visible-stop branch can resurrect a contradicted low-value duplicate.
                        if path.start is not None and path.start.next is not None and path.start.next.tile != nextTile:
                            continue
                        nextArmy.include_path(path)
                        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                            logbook.info(f'respecting army {str(nextArmy)} SPLIT fog path: {str(path)}')

                        self._move_fogged_army_along_path(nextArmy, path, armyAlreadyPopped=True)
                        if self.log_debug:
                            logbook.info(
                                f'FOG_SPLIT_MOVE_RESULT turn={self.map.turn} army={nextArmy} path={path} '
                                f'scrapped={nextArmy.scrapped} '
                                f'tile={nextArmy.tile} tileArmy={nextArmy.tile.army} value={nextArmy.value}')
                        if nextArmy.scrapped:
                            if self.log_debug:
                                logbook.info(
                                    f'FOG_SPLIT_BREAK_POST_MOVE turn={self.map.turn} army={nextArmy} path={path} '
                                    f'scrapped={nextArmy.scrapped}')
                            break

                        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                            logbook.info(f'AFTER: army {str(nextArmy)}: {str(nextArmy.expectedPaths)}')
                    if not nextArmy.scrapped:
                        self.armies[nextArmy.tile] = nextArmy

            elif len(fogPathNexts) == 1:
                if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'FOG DEBUG: Army {str(army)} has single path, moving normally')
                for path in army.expectedPaths:
                    if path is not None and path.start.next is not None and path.start.next.tile.visible:
                        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                            logbook.info(f'for army {str(army)} ignoring fog path move into visible: {str(path)}')
                        if path.start.tile == army.tile and army.entangledValue is not None:
                            self.scrap_army(army, scrapEntangled=True)
                        continue

                    if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                        logbook.info(f'respecting army {str(army)} fog path: {str(path)}')

                    self._move_fogged_army_along_path(army, path)

                    if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                        logbook.info(f'AFTER: army {str(army)}: {str(army.expectedPaths)}')

            if anyNextVisible:
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_leave_nonentangled_city_army_after_fog_split
                # covers a fog hypothesis that split onto 5,8 and 5,10 while its visible-next
                # "stay" paths were dropped by the visible-path filter above. anyNextVisible is
                # set while grouping the PRE-filter paths, so it stays true even when no
                # stay-branch survives into fogPathNexts; unconditionally restoring
                # origTile.army then resurrected the pre-split 56 on the emptied city at 5,9
                # after the split clones had already cleared it, letting a later
                # get_or_create_army_at mint a duplicate non-entangled army next to the
                # entangled alternatives. Only restore the original tile's army when a
                # stay-branch actually survived filtering (origTile remains a destination).
                if origTile in fogPathNexts and not origTile.visible:
                    origTile.army = origTileArmy

            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_leave_nonentangled_city_army_after_fog_split
            # - the pre-split revert recorded above is inherited by every split clone via
            # Army.clone(); stamp the post-split tile value so a dying clone's restore
            # subtracts only its own delta instead of resurrecting the accumulated
            # predictions of sibling alternatives that have since vacated the tile.
            if origTile in army.fogTileReverts:
                army.fogTileReverts[origTile].postArmy = origTile.army

    def clean_up_armies(self):
        for army in list(self.armies.values()):
            if army is not None and army.tile.visible:
                army.last_seen_turn = self.map.turn

            if army.scrapped:
                logbook.info(f"Army {str(army)} was scrapped last turn, deleting.")
                if army.tile in self.armies and self.armies[army.tile] == army:
                    del self.armies[army.tile]
                continue
            elif (army.player == self.map.player_index or army.player in self.map.teammates) and not army.tile.visible:
                logbook.info(f"Army {str(army)} was ours but under fog now, so was destroyed. Scrapping.")
                self.scrap_army(army, scrapEntangled=True)
            elif army.tile.visible and len(army.entangledArmies) > 0 and army.tile.player == army.player:
                if army.tile.army * 1.2 > army.value > (army.tile.army - 1) * 0.8:
                    # we're within range of expected army value, resolve entanglement :D
                    logbook.info(f"Army {str(army)} was entangled and rediscovered :D disentangling other armies")
                    self.resolve_entangled_armies(army)
                else:
                    logbook.info(
                        f"Army {str(army)} was entangled at this tile, but army value doesn't match expected?\n  - NOT army.tile.army * 1.2 ({army.tile.army * 1.2}) > army.value ({army.value}) > (army.tile.army - 1) * 0.8 ({(army.tile.army - 1) * 0.8})")
                    for entangled in army.entangledArmies:
                        logbook.info(f"    removing {str(army)} from entangled {str(entangled)}")
                        try:
                            entangled.entangledArmies.remove(army)
                        except:
                            pass
                    if army.tile in self.armies and self.armies[army.tile] == army:
                        del self.armies[army.tile]
                continue
            elif army.tile.delta.gainedSight and (
                    army.tile.player == -1 or (army.tile.player != army.player and len(army.entangledArmies) > 0)):
                logbook.info(
                    f"Army {str(army)} just uncovered was an incorrect army prediction. Disentangle and remove from other entangley bois")
                for entangled in army.entangledArmies:
                    logbook.info(f"    removing {str(army)} from entangled {str(entangled)}")
                    try:
                        entangled.entangledArmies.remove(army)
                    except:
                        pass

                if army.tile in self.armies and self.armies[army.tile] == army:
                    del self.armies[army.tile]

    # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
    # extracted so the caller can defer _check_over_elimination during the whole loop and run
    # each affected player's reset+re-limit once after the last event is recorded.
    def _process_emergences(self, trackingArmies: typing.Dict[Tile, 'Army'], skip: typing.Set[Tile]) -> None:
        """
        Runs the per-tile emergence resolution loop over map.army_emergences for this scan:
        move-into-fog detection, fog-source pathing via handle_unaccounted_delta, and tracking
        the resolved armies.

        @param trackingArmies: destination map for armies resolved this scan (tile -> Army).
        @param skip: tiles already handled this scan that later passes must not reprocess.
        """
        for tile, diffTuple in self.map.army_emergences.items():
            emergedAmount, emergingPlayer = diffTuple
            if emergingPlayer == -1:
                continue
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
            # deltas on our own tiles are accounting noise (we see everything we own), never a
            # fog emergence; the enemy-style pipeline below is meaningless for our own player.
            if emergingPlayer == self.map.player_index:
                continue

            self.should_recalc_fog_land_by_player[emergingPlayer] = True

            self.unaccounted_tile_diffs[tile] = emergedAmount
            # self.unaccounted_tile_diffs[tile] = emergedAmount
            # map has already dealt with ALL possible perfect-information moves.

            isMoveIntoFog = (
                (
                    False
                    # (tile.delta.oldOwner == tile.player and tile.player != self.map.player_index)
                    or 0 - Tile.get_move_half_amount(tile.delta.oldArmy) == emergedAmount
                    or 0 - tile.delta.oldArmy + 1 == emergedAmount
                )
                and emergedAmount < 0  # must be negative emergence to be a move into fog
            )

            try:
                existingArmy = self.armies[tile]
            except KeyError:
                existingArmy = None

            if isMoveIntoFog:
                if tile.delta.gainedSight and existingArmy:
                    logbook.info(
                        f'gainedSight splitting existingArmy back into fog 1 - emerged {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} because it appears to have been a move INTO fog. Will be tracked via emergence.')
                    self.try_split_fogged_army_back_into_fog(existingArmy, trackingArmies)
                    skip.add(tile)
                else:
                    logbook.info(f'IGNORING maps determined unexplained emergence of {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} because it appears to have been a move INTO fog. Will be tracked via emergence.')
                continue

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_leave_behind_fog_armies_after_obvious_emergence_what_the_fuck -
            # a large negative unexplainedDelta on a tile that gained sight this turn is speculative belief correction, not a
            # real departure: the tile was invisible last turn so delta.oldArmy was our own guess (a dead entangled branch had
            # deposited +54 on the fog tile; the reveal showed a2 -> -54). No real stack was ever observed on the tile, so none
            # could have departed it - minting a fog-source tracker for |delta| manufactures armies out of belief error. When a
            # tracker already sits on the tile the split-back paths handle genuine departures, so only guard the mint path.
            if tile.delta.gainedSight and emergedAmount < 0 and existingArmy is None:
                logbook.info(
                    f'IGNORING maps determined unexplained emergence of {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} because the tile gained sight this turn and the negative delta corrects speculative fog belief, not a real departure.')
                continue

            # Jump straight to fog source detection.
            if tile.delta.toTile is not None:
                # the map does its job too well and tells us EXACTLY where the army emerged from, but armytracker wants the armies final destination and will re-do that work itself, so use the toTile.
                # tile = tile.delta.toTile
                if tile.delta.toTile in skip:
                    continue

            if tile.isCity and tile.discovered:
                logbook.info(f'(TEMP NOT IG???) IGNORING maps determined unexplained emergence of {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} because it was a discovered city..?')
                # continue

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_clear_fog_source_on_positive_reveal_below_prediction -
            # A stale prediction can exceed the visible stack even when the delta shows an arrival.
            # Only a negative delta can justify pushing the tracked army back into fog.
            if emergedAmount < 0 and existingArmy and existingArmy.player == tile.player and existingArmy.value + 1 > tile.army:
                logbook.info(f'TODO CHECK IF EVER CALLED splitting existingArmy back into fog 2 - emerged {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} because it appears to have been a move INTO fog. Will be tracked via emergence.')
                self.try_split_fogged_army_back_into_fog(existingArmy, trackingArmies)
                skip.add(tile)
                continue

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_collision_backwards_into_fog -
            # when the map already attributed an arrival INTO this tile (delta.fromTile set), a
            # negative unexplained residual is mutual-collision bookkeeping (the entering stacks
            # destroyed each other), not a departure: a tile cannot have armies both arrive and
            # leave in one move. Minting a fog-source tracker for it manufactures a phantom stack
            # and resolve_fog_emergence then defaces real beliefs along the guessed source path
            # (12,9 residual -242 wrote a1 over our correctly-predicted b2 at 14,8).
            if tile.delta.fromTile is not None and emergedAmount < 0:
                logbook.info(
                    f'IGNORING maps determined unexplained emergence of {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} because an arrival was already attributed into it from {repr(tile.delta.fromTile)}; the negative residual is collision bookkeeping, not a departure.')
                continue

            if emergedAmount < 0:
                emergedAmount = 0 - emergedAmount

            logbook.info(f'Respecting maps determined unexplained emergence of {emergedAmount} by player {emergingPlayer} on tile {repr(tile)} (from tile if known {repr(tile.delta.fromTile)})')
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_shouldnt_add_extra_tracker_beside_real_stack -
            # resolve_fog_emergence can reset the wrong undiscovered fog guess on the source tile, which also
            # clears delta.toTile before this scanner can move the resolved fog army to the visible emergence
            # destination. Capture the map-attributed destination up front so the emergence still consumes the
            # source fog army and emerges under that army's identity instead of minting a separate tracker.
            emergenceDestTile = tile.delta.toTile
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_drop_fog_armies_when_enemy_fog_pool_exhausted -
            # positive fog emergences are the depletion evidence that lets verification retire exhausted tracked fog families.
            self._fog_emergence_players_this_turn.add(emergingPlayer)
            emergedArmy = self.handle_unaccounted_delta(tile, emergingPlayer, emergedAmount)
            if emergedArmy is not None:
                if emergenceDestTile is not None and emergenceDestTile.player == emergedArmy.player:
                    self.army_moved(emergedArmy, emergenceDestTile, trackingArmies)
                    skip.add(emergenceDestTile)
                else:
                    trackingArmies[tile] = emergedArmy
            skip.add(tile)

    def track_army_movement(self):
        # TODO tile.delta.imperfectArmyDelta

        # for army in list(self.armies.values()):
        #    self.determine_army_movement(army, adjArmies)
        trackingArmies = {}
        skip = set()

        # for tile in self.map.get_all_tiles():
        #     if tile.delta.armyDelta != 0 and not tile.delta.gainedSight and not tile.delta.lostSight:
        #         self.unaccounted_tile_diffs[tile] = tile.delta.armyDelta

        with self.perf_timer.begin_move_event('ArmyTracker move respect'):
            if self.lastMove is not None:
                with self.perf_timer.begin_move_event('ArmyTracker move respect own move'):
                    playerMoveArmy = self.get_or_create_army_at(self.lastMove.source)
                    playerMoveArmy.player = self.map.player_index
                    playerMoveArmy.value = self.lastMove.source.delta.oldArmy - 1
                    self.try_track_own_move(playerMoveArmy, skip, trackingArmies)

            with self.perf_timer.begin_move_event('ArmyTracker move respect other players'):
                for player in self.map.players:
                    if player.index == self.map.player_index:
                        continue
                    if player.last_move is not None:
                        src: Tile
                        dest: Tile
                        src, dest, movedHalf = player.last_move

                        try:
                            armyAtSrc = self.armies[src]
                        except KeyError:
                            continue

                        if armyAtSrc.player == player.index:
                            logbook.info(f'RESPECTING MAP DETERMINED PLAYER MOVE {str(src)}->{str(dest)} BY p{player.index} FOR ARMY {str(armyAtSrc)}')
                            with self.perf_timer.begin_move_event('ArmyTracker move respect army_moved'):
                                self.army_moved(armyAtSrc, dest, trackingArmies, dontUpdateOldFogArmyTile=True)  # map already took care of this for us
                            skip.add(src)
                            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_duplicate_army_out_of_fog covers a visible enemy move that the map already resolved from source to destination. Skipping only the source lets the later try_track_army pass reprocess the destination delta as if the same army moved again into adjacent fog, creating a duplicate tracker.
                            skip.add(dest)
                        else:
                            logbook.info(f'ARMY {str(armyAtSrc)} AT SOURCE OF PLAYER {player.index} MOVE {str(src)}->{str(dest)} DID NOT MATCH THE PLAYER THE MAP DETECTED AS MOVER, SCRAPPING ARMY...')
                            with self.perf_timer.begin_move_event('ArmyTracker move respect scrap_army'):
                                self.scrap_army(armyAtSrc, scrapEntangled=False)

        with self.perf_timer.begin_move_event('ArmyTracker emergence pathing'):
            self.unaccounted_tile_diffs: typing.Dict[Tile, int] = {}
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
            # defer over-elimination checks until every emergence this scan has been processed
            # into uneliminated_emergence_events; then each affected player re-limits once in
            # the drain below instead of each new event resetting + replaying all prior events
            # (O(events x map-wide BFS) on mass reveals like player captures).
            self._defer_emergence_over_elim_checks = True
            try:
                self._process_emergences(trackingArmies, skip)
            finally:
                self._defer_emergence_over_elim_checks = False
            if len(self._deferred_over_elim_players) > 0:
                logbook.info(
                    f'running deferred over-elimination checks for players {sorted(self._deferred_over_elim_players)} '
                    f'after processing {len(self.map.army_emergences)} emergence events this scan')
            for deferredPlayer in sorted(self._deferred_over_elim_players):
                self._check_over_elimination(deferredPlayer)
            self._deferred_over_elim_players.clear()

        with self.perf_timer.begin_move_event('ArmyTracker lastmove loop'):
            for tile in self.map.get_all_tiles():
                if tile in skip:
                    continue
                if self.lastMove is not None and tile == self.lastMove.source:
                    continue
                if tile.delta.oldOwner == self.map.player_index:
                    # we track our own moves elsewhere
                    continue
                if tile.delta.toTile is None:
                    continue
                if tile.isUndiscoveredObstacle or tile.isMountain:
                    msg = f'are we really sure {str(tile)} moved to {str(tile.delta.toTile)}'
                    if BYPASS_TIMEOUTS_FOR_DEBUGGING:
                        raise AssertionError(msg)
                    else:
                        logbook.error(msg)
                        continue
                if tile.delta.toTile.isMountain:
                    msg = f'are we really sure {str(tile.delta.toTile)} was moved to from {str(tile)}'
                    if BYPASS_TIMEOUTS_FOR_DEBUGGING:
                        raise AssertionError(msg)
                    else:
                        logbook.error(msg)
                        continue

                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_track_moved_army_when_chase_on_priority_loss
                # The tracker that occupied this tile may already have been moved onto delta.toTile this scan (e.g. the
                # priority-loss chase inside an opponent collision resolution). When it has, the departure is already
                # honored; minting a fresh army at the vacated source and marching it onto the same destination just
                # duplicates/scraps the tracker that already followed the real move.
                honoredArmy = trackingArmies.get(tile.delta.toTile)
                if (
                    honoredArmy is not None
                    and honoredArmy.player == tile.delta.oldOwner
                    and honoredArmy.path.tail is not None
                    and honoredArmy.path.tail.prev is not None
                    and honoredArmy.path.tail.prev.tile == tile
                ):
                    logbook.info(f'lastmove loop: departure {str(tile)}->{str(tile.delta.toTile)} already honored by {str(honoredArmy)}, skipping.')
                    # mirrors the RESPECTING PLAYER MOVE path above: the departure was resolved by moving the
                    # existing tracker, so claim both tiles to keep try_track/find_new_armies from reprocessing.
                    skip.add(tile)
                    skip.add(tile.delta.toTile)
                    continue

                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_by_leaving_fog_army_behind_on_fog_emergence__colliding_with_1
                # When the map detects a move OUT of a fog tile that we have no tracked army on, the army that actually
                # produced that move is deeper in the fog. Example: enemy moves 10,12->11,12->11,11 while we collide at
                # 11,11 with a 1; the map detects 11,12->11,11 (so 11,12 has no unexplained delta and the emergence
                # loop above is skipped), but our real tracked army is stranded back at 10,12. Blindly creating a fresh
                # army at the fog source (11,12) here would duplicate that stranded army. Instead, first trace the move
                # source back through the fog via the emergence path finder; if it resolves to an existing tracked army
                # (the stranded 73 at 10,12), consume/advance that army forward instead of leaving a duplicate behind.
                armyDetectedAsMove = None
                sourcedFromFog = False
                if not tile.visible and tile not in self.armies and tile.delta.armyDelta != 0 and tile not in self.skip_emergence_tile_pathings:
                    # Only reuse a fog source that traces back to an EXISTING tracked army of this player (the stranded
                    # army deeper in the fog, e.g. the 73 at 10,12). A normal enemy move out of the fog has no such
                    # deeper tracked army; resolving a speculative fog path there (as full handle_unaccounted_delta
                    # does, via use_fog_source_path_and_increase_emergence) corrupts fog predictions
                    # (test_should_not_resolve_fog_path_for_normal_move). So we find the source path ourselves and only
                    # resolve it when it consumes a real tracked army, skipping the emergence-increase side effects.
                    fogSourceDelta = abs(tile.delta.armyDelta)
                    fogSourceDepthLimit = self.get_emergence_max_depth_to_general_or_none(tile.player, tile, fogSourceDelta, useOpponentKnownFogTileArmy=False)
                    sourceFogArmyPath = self.find_fog_source(tile.player, tile, fogSourceDelta, depthLimit=fogSourceDepthLimit)
                    if sourceFogArmyPath is not None:
                        leadsToTrackedArmy = False
                        node = sourceFogArmyPath.start.next
                        while node is not None:
                            existing = self.armies.get(node.tile)
                            if existing is not None and self.is_friendly_team(existing.player, tile.player):
                                leadsToTrackedArmy = True
                                break
                            node = node.next
                        if leadsToTrackedArmy:
                            armyDetectedAsMove = self.resolve_fog_emergence(tile.player, sourceFogArmyPath, tile)
                            if armyDetectedAsMove is not None:
                                sourcedFromFog = True
                                logbook.info(f'Map detected move out of fog {str(tile)}->{str(tile.delta.toTile)}; sourced from existing fog army {str(armyDetectedAsMove)} instead of creating a duplicate.')
                if armyDetectedAsMove is None:
                    armyDetectedAsMove = self.get_or_create_army_at(tile)
                logbook.info(f'Map detected army move, honoring that: {str(tile)}->{str(tile.delta.toTile)}')
                self.army_moved(armyDetectedAsMove, tile.delta.toTile, trackingArmies)
                if sourcedFromFog:
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_by_leaving_fog_army_behind_on_fog_emergence__colliding_with_1
                    # We just advanced a stranded fog army forward onto the (now visible) destination. The map leaves a
                    # stale positive army delta on the fog source tile (its predicted pre-move army), which the later
                    # try_track_army pass would otherwise re-interpret as the destination army "moving into fog" back
                    # onto the source, recreating a duplicate there. Mark source and destination as handled (mirroring
                    # the emergence loop above) so the sourced army is not reprocessed and no phantom is left behind.
                    skip.add(tile)
                    if tile.delta.toTile is not None:
                        skip.add(tile.delta.toTile)
                if tile.delta.toTile.isUndiscoveredObstacle:
                    # if map detected a move into an obstacle, then
                    toTile = self.map.tiles_by_index[tile.delta.toTile.tile_index]
                    toTile.isCity = True
                    toTile.player = armyDetectedAsMove.player
                    toTile.army = armyDetectedAsMove.value
                    logbook.warning(f'CONVERTING {str(tile.delta.toTile)} UNDISCOVERED MOUNTAIN TO CITY DUE TO MAP SAYING DEFINITELY TILE MOVED THERE. {str(tile)}->{str(tile.delta.toTile)}')
                armyDetectedAsMove.update()
                if not tile.delta.toTile.visible:
                    # map knows what it is doing, force tile army update.
                    armyDetectedAsMove.value = tile.delta.toTile.army - 1

        with self.perf_timer.begin_move_event('ArmyTracker try_track_army loop'):
            for army in sorted(self.armies.values(), key=lambda a: self.map.get_distance_between(self.general, a.tile)):
                # any of our armies CANT have moved (other than the one handled explicitly above), ignore them, let other armies collide with / capture them.
                if army.player == self.map.player_index:
                    if army.last_moved_turn < self.map.turn - 1 and army.tile.army < self.track_threshold:
                        self.scrap_army(army, scrapEntangled=False)
                    else:
                        army.update()
                    continue

                self.try_track_army(army, skip, trackingArmies)

        with self.perf_timer.begin_move_event('ArmyTracker scrap unmoved'):
            self.scrap_unmoved_low_armies()

        for armyDetectedAsMove in trackingArmies.values():
            self.armies[armyDetectedAsMove.tile] = armyDetectedAsMove

        with self.perf_timer.begin_move_event('ArmyTracker clean up armies'):
            self.clean_up_armies()

    def find_visible_source(self, tile: Tile):
        if tile.delta.armyDelta == 0:
            return None

        for adjacent in tile.movable:
            isMatch = False
            unexplainedAdjDelta = self.unaccounted_tile_diffs.get(adjacent, adjacent.delta.armyDelta)
            if tile.delta.armyDelta + unexplainedAdjDelta == 0:
                isMatch = True

            if isMatch:
                logbook.info(
                    f"  Find visible source  {str(tile)} ({tile.delta.armyDelta}) <- {adjacent.toString()} ({unexplainedAdjDelta}) ? {isMatch}")
                return adjacent

        # try more lenient
        for adjacent in tile.movable:
            isMatch = False
            unexplainedAdjDelta = self.unaccounted_tile_diffs.get(adjacent, adjacent.delta.armyDelta)
            if 2 >= tile.delta.armyDelta + unexplainedAdjDelta >= -2:
                isMatch = True

            logbook.info(
                f"  Find visible source  {str(tile)} ({tile.delta.armyDelta}) <- {adjacent.toString()} ({unexplainedAdjDelta}) ? {isMatch}")
            if isMatch:
                return adjacent

        return None

    def army_moved(
            self,
            army: Army,
            toTile: Tile,
            trackingArmies: typing.Dict[Tile, Army],
            dontUpdateOldFogArmyTile=False,
            allowVisiblePlayerMismatch=False,
    ):
        """

        @param army:
        @param toTile:
        @param trackingArmies:
        @param dontUpdateOldFogArmyTile: If True, will not update the old fogged army tile to be 1
        @return:
        """
        oldTile = army.tile
        if self.log_debug:
            logbook.info(
                f'ARMY_MOVED_START turn={self.map.turn} army={army} oldTile={oldTile} toTile={toTile} '
                f'oldTileArmy={oldTile.army} toTileArmy={toTile.army} oldTileVisible={oldTile.visible} toTileVisible={toTile.visible} '
                f'dontUpdateOldFogArmyTile={dontUpdateOldFogArmyTile} armyValue={army.value} armyPlayer={army.player} '
                f'toTilePlayer={toTile.player} oldDelta={oldTile.delta.armyDelta} toDelta={toTile.delta.armyDelta}')
        existingArmy = self.armies.pop(army.tile, None)
        if army.visible and toTile.was_visible_last_turn(): # or visible?
            if army.player in self.player_moves_this_turn:
                logbook.error(f'Yo, we think player {army.player} moved twice this turn...? {str(army)} -> {str(toTile)}')

            self.player_moves_this_turn.add(army.player)

        try:
            existingTracking = trackingArmies[toTile]
        except KeyError:
            existingTracking = None

        if (
            existingTracking is None
            or existingTracking.value < army.value
            or existingTracking.player != toTile.player
        ):
            trackingArmies[toTile] = army

        try:
            potentialMergeOrKilled = self.armies[toTile]
        except KeyError:
            potentialMergeOrKilled = None
        if self.log_debug:
            logbook.info(
                f'ARMY_MOVED_COLLISION_CHECK turn={self.map.turn} army={army} toTile={toTile} '
                f'existingArmyFromOldTile={existingArmy} potentialMergeOrKilled={potentialMergeOrKilled} '
                f'existingTracking={existingTracking}')
        if potentialMergeOrKilled is not None:
            if potentialMergeOrKilled.player == army.player:
                self.merge_armies(army, potentialMergeOrKilled, toTile, trackingArmies)
            elif toTile.visible and toTile.army <= 1 and toTile.delta.armyDelta < 0:
                possibleMovedTarget = None
                candidateMovedTargets = []
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_track_moved_army_when_chase_on_priority_loss
                # depends on a priority-lost enemy stack being chased to the destination map bookkeeping already
                # attributed its departure to (toTile.delta.toTile, set by their recorded move). Guessing among the
                # moving player's adjacent tiles can drag the tracker onto a tile it never moved to while a fresh
                # phantom tracker mints on the real destination.
                if toTile.delta.toTile is not None:
                    possibleMovedTarget = toTile.delta.toTile
                else:
                    for adjacent in toTile.movable:
                        if adjacent.isMountain or adjacent.player != army.player or not adjacent.visible:
                            continue
                        candidateMovedTargets.append(adjacent)
                        if possibleMovedTarget is not None:
                            possibleMovedTarget = None
                            break
                        possibleMovedTarget = adjacent
                logbook.info(
                    f"  Priority-loss chase candidates for {potentialMergeOrKilled} from {toTile}: "
                    f"{[adjacent.toString() for adjacent in candidateMovedTargets]}")
                if possibleMovedTarget is None and len(candidateMovedTargets) > 0:
                    targetGeneral = self.map.generals[potentialMergeOrKilled.player]
                    if targetGeneral is not None:
                        bestDist = None
                        for adjacent in candidateMovedTargets:
                            dist = abs(adjacent.x - targetGeneral.x) + abs(adjacent.y - targetGeneral.y)
                            if bestDist is None or dist < bestDist:
                                bestDist = dist
                                possibleMovedTarget = adjacent
                            elif dist == bestDist:
                                possibleMovedTarget = None
                if possibleMovedTarget is not None:
                    logbook.info(f"  Army {potentialMergeOrKilled} was chased off priority-lost tile {toTile} to {possibleMovedTarget}")
                    self.army_moved(potentialMergeOrKilled, possibleMovedTarget, trackingArmies, allowVisiblePlayerMismatch=True)
                elif toTile.delta.toTile is None:
                    self.collide_armies(army, potentialMergeOrKilled, toTile, trackingArmies)
            elif toTile.delta.toTile is None:
                self.collide_armies(army, potentialMergeOrKilled, toTile, trackingArmies)

        army.update_tile(toTile)

        if army.value < -1 or (army.player != army.tile.player and army.tile.visible and not allowVisiblePlayerMismatch):
            logbook.info(f"    Army {str(army)} scrapped for being negative or run into larger tile")
            self.scrap_army(army, scrapEntangled=False)
        if army.tile.visible and len(army.entangledArmies) > 0:
            self.resolve_entangled_armies(army)

        if not oldTile.visible and not dontUpdateOldFogArmyTile:
            oldTile.army = 1
            oldTile.player = army.player
            if self.map.is_army_bonus_turn:
                oldTile.army += 1
            if oldTile.isCity or oldTile.isGeneral and self.map.is_city_bonus_turn:
                oldTile.army += 1

        # if not toTile.visible:
        #     toTile.player = army.player

        if army.scrapped:
            army.expectedPaths = []
        else:
            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_collide_entangled_and_de_entangle_multiple_armies_correctly depends on a visible moved army being present in self.armies before later same-turn fog emergence resolution. Otherwise an entangled sibling can be moved onto the same visible tile without colliding with the already-emerged army.
            self.armies[toTile] = army
            # Ok then we need to recalculate the expected path.
            # TODO detect if enemy army is likely trying to defend
            if self.log_debug:
                logbook.info(
                    f'EXPECTED_PATH_DEBUG_CALL context=army_moved turn={self.map.turn} army={army} '
                    f'tile={army.tile} oldTile={oldTile} toTile={toTile} value={army.value} tileArmy={army.tile.army} '
                    f'visible={army.tile.visible} discovered={army.tile.discovered}')
            army.expectedPaths = ArmyTracker.get_army_expected_path(self.map, army, self.general, self.player_targets, log_debug=self.log_debug)
            # logbook.info(f'set army {str(army)} expected paths to {str(army.expectedPaths)}')

        if army.last_seen_turn > self.map.turn - 6:
            army.last_moved_turn = self.map.turn - 1
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_TRACE_SET_LAST_MOVED turn={self.map.turn} context=army_moved army={army} '
                    f'tile={army.tile} lastSeen={army.last_seen_turn} newLastMoved={army.last_moved_turn} '
                    f'expectedPaths={[str(path) for path in army.expectedPaths]}')

        for listener in self.notify_army_moved:
            listener(army)
        if self.log_debug:
            logbook.info(
                f'ARMY_MOVED_COMPLETE turn={self.map.turn} army={army} oldTile={oldTile} toTile={toTile} '
                f'oldTileArmyAfter={oldTile.army} toTileArmyAfter={toTile.army} valueAfter={army.value} '
                f'scrapped={army.scrapped} expectedPaths={[str(path) for path in army.expectedPaths]}')

    def scrap_army(self, army: Army, scrapEntangled: bool = False):
        if self.log_debug:
            logbook.info(
                f'ARMY_SCRAP turn={self.map.turn} army={army} scrapEntangled={scrapEntangled} '
                f'tile={army.tile} tileArmy={army.tile.army} value={army.value} '
                f'entangledValue={army.entangledValue} entangled={[str(entangled) for entangled in army.entangledArmies]}')
        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_dup_stack_across_adjacent_fog_tiles
        # covers split-clone compounding on a vacated tile (1XWwleuVP t437):
        # every split clone shallow-inherits the parent's fogTileReverts ledger
        # (Army.clone copies the dict), so when one clone died its restore wrote
        # the departed stack back onto 12,8 (85), and the next dying clone's
        # restore added the SAME stack again on top (85+84=169) - minting
        # doubled phantom tracker P v168 where truth had nothing. The departure
        # history belongs to the surviving entangled family: while any sibling
        # hypothesis is still alive the departure entries must not restore.
        # scrapEntangled=True means the whole family is dying together, so the
        # un-do still applies then.
        self.restore_fog_tile_reverts(army, skip_departures_with_live_family=not scrapEntangled)
        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_split_entangled_pair_asymmetrically
        # covers a scrapped entangled alternative leaving its own speculative tile
        # claim behind: the dead clone's fog tile kept its temp prediction + owner,
        # so find_new_armies minted an independent non-entangled tracker on it the
        # next turn (a second tracker group for one real stack). A temp-fog belief
        # on the tile this army still claims is its own guess - subtract the dead
        # claim so the residue can't re-enter as a fresh tracker. Non-prediction
        # beliefs are real last-seen knowledge and must not be destroyed.
        if (not army.tile.visible
                and army.tile.isTempFogPrediction
                and self.armies.get(army.tile) is army
                and army.tile.army > 1):
            army.tile.army = max(1, army.tile.army - (army.value + 1))
        army.scrapped = True
        if scrapEntangled:
            for entangledArmy in army.entangledArmies:
                self.restore_fog_tile_reverts(entangledArmy)
                entangledArmy.scrapped = True
            self.resolve_entangled_armies(army)
        else:
            for entangledArmy in army.entangledArmies:
                # entanglement references must stay bidirectional outside of
                # split/scrap operations: a dead army left in a surviving
                # siblings list gets serialized into the entangled tile pipes
                # and the txtmap loader resurrects it as a value-0 hollow
                # army. Merges can leave duplicate entries, so strip every
                # occurrence, not just the first.
                while army in entangledArmy.entangledArmies:
                    entangledArmy.entangledArmies.remove(army)

    def restore_fog_tile_reverts(self, army: Army, skip_departures_with_live_family: bool = False):
        liveSiblings = [entangled for entangled in army.entangledArmies if not entangled.scrapped] if skip_departures_with_live_family else []
        for revertKey, revert in army.fogTileReverts.items():
            logbook.info(
                f'FOG_TILE_REVERT_APPLY turn={self.map.turn} army={army} tile={revert.tile} '
                f'currentArmy={revert.tile.army} currentPlayer={revert.tile.player} currentTempFog={revert.tile.isTempFogPrediction} '
                f'revertArmy={revert.army} revertPlayer={revert.player} revertTempFog={revert.isTempFogPrediction} '
                f'revertPostArmy={revert.postArmy}')
            # NEVER modify visible tile army values
            if not revert.tile.visible:
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_compound_shared_revert_entries_in_emergence_scraps
                # - split clones shallow-inherit the ledger, so the same entry
                # object is restored once per dying sibling unless consumed:
                # tile 17,7 compounded 1 -> 160 -> 319 -> 478 -> 637 in
                # 6BogjdW-7 t1133 (one real +269 emergence), minting phantom
                # s v636 that snowballed to v3816 x2 by t1143. Skips above do
                # not consume - the undo must survive for a later legit death.
                if revert.restored:
                    continue
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_skip_stale_fog_revert_player_change_after_general_prediction_corrected covers a stale fog prediction revert recorded before a tile was corrected into a general. Once the tile is a confirmed general with an owner, the old fog snapshot must not demote it back to unknown/enemy ownership.
                if revert.tile.isGeneral and revert.tile.player != revert.player and revert.tile.player != -1:
                    logbook.warn(
                        f'FOG_TILE_REVERT_SKIP_GENERAL_OWNER turn={self.map.turn} army={army} tile={revert.tile} '
                        f'currentArmy={revert.tile.army} currentPlayer={revert.tile.player} currentTempFog={revert.tile.isTempFogPrediction} '
                        f'revertArmy={revert.army} revertPlayer={revert.player} revertTempFog={revert.isTempFogPrediction} '
                        f'revertPostArmy={revert.postArmy}')
                    continue
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_leave_nonentangled_city_army_after_fog_split
                # covers the multiplication this prevents: a revert snapshot taken
                # at claim time includes OTHER armies' predictions accumulated on
                # the tile (same-player adds write tile.army += army.value).
                # Restoring that snapshot on death resurrected 245 onto 5,7 in
                # 4gIv_HBLAC t490 - value owned by armies that had already moved
                # on - minting a duplicate non-entangled tracker via get_or_create.
                # postArmy makes the restore subtractive: the tile keeps its
                # pre-claim value PLUS everything written since the claim (later
                # predictions, increments, later clears), so only the dying
                # army's own delta is undone. Reverts without postArmy were
                # recorded before post-claim tracking (serialized state); the
                # snapshot can't be verified against the world that came after,
                # so it must never inflate the tile.
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_split_entangled_pair_asymmetrically
                # covers a scrapped entangled clone restoring parent-inherited reverts
                # onto tiles its live siblings now claim: cloning copies the parent's
                # revert ledger, so a dead branch's revert for a sibling's tile
                # restored the pre-claim snapshot and erased the sibling's live claim
                # (17,9 -> army 1 player -1 in cbv_SysST t200). When a live unscrapped
                # army still claims the tile, its current belief is wanted state, not
                # this dead branch's residue - skip the revert.
                resident = self.armies.get(revert.tile)
                if resident is not None and resident is not army and not resident.scrapped:
                    continue
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_resurrect_departed_fog_stack_when_tracker_dies_fighting
                # covers a real enemy stack that walked 13,10->...->14,16 through
                # fog, then died attacking our visible tile (EbLlMCQ4k t337).
                # Departure-type entries (postArmy < revert.army: this army's own
                # write REMOVED the stack from the tile) restored the
                # pre-departure stack value - resurrecting a stack that provably
                # walked away and died, minting duplicate tracker x via
                # get_or_create (live vision then showed b24 on BOTH 13,10 and
                # 14,10; truth: b1/b2). An army scrapped while standing on a
                # visible tile proved its route was real - a stack can only
                # reach a visible tile by actually departing each fog tile on
                # the way. Its departure-clears are history, not speculation, so
                # the restore that would resurrect it must be skipped. Fogged
                # scrapped hypotheses keep the restore: their clears were never
                # proven real.
                if (army.tile.visible
                        and revert.postArmy is not None
                        and revert.postArmy < revert.army):
                    continue
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_dup_stack_across_adjacent_fog_tiles
                # - clone() shallow-copies fogTileReverts, so a split clone's
                # inherited entries are the same objects in every sibling's
                # ledger. A departure-type entry (postArmy < revert.army) that
                # is shared with a live sibling is the family's collective
                # history, not this dead clone's private speculation: restoring
                # it once per dying clone compounds the departed stack on the
                # vacated tile (85 -> 169 on 12,8 in 1XWwleuVP t437, minting
                # doubled phantom P v168). Entries the clone recorded itself
                # post-split are not in any sibling's ledger and still restore
                # (test_should_not_duplicate_army_back_into_fog_on_small_player_army_collision
                # needs that private-speculation undo even with siblings alive).
                # test_should_not_duplicate_army_back_into_fog_on_small_player_army_collision
                # needs the shared-entry restore when the dying army still sits
                # ON the revert tile (f@7,11 restoring 7,11): its presence there
                # means the family never actually completed that departure, so
                # the entry is stale speculation that must be un-done. Only when
                # the dying army has itself moved off the tile is the departure
                # proven real for the surviving family.
                if (revert.postArmy is not None
                        and revert.postArmy < revert.army
                        and revert.tile is not army.tile
                        and liveSiblings):
                    sharedWithLiveSibling = False
                    for sibling in liveSiblings:
                        if sibling.fogTileReverts.get(revertKey) is revert:
                            sharedWithLiveSibling = True
                            break
                    if sharedWithLiveSibling:
                        continue
                if revert.postArmy is not None:
                    revert.tile.army = max(1, revert.army + (revert.tile.army - revert.postArmy))
                revert.tile.player = revert.player
                revert.tile.isTempFogPrediction = revert.isTempFogPrediction
                revert.restored = True
        army.fogTileReverts = {}

    def resolve_entangled_armies(self, army):
        if len(army.entangledArmies) > 0:
            logbook.info(f"{str(army)} resolving {len(army.entangledArmies)} entangled armies")
            resolvedByTile: typing.Set[Tile] = set()
            for entangledArmy in army.entangledArmies:
                logbook.info(f"    {entangledArmy.toString()} entangled, entangledValue {entangledArmy.entangledValue}")
                if entangledArmy.tile in self.armies and self.armies[entangledArmy.tile] == entangledArmy:
                    del self.armies[entangledArmy.tile]
                entangledArmy.scrapped = True
                if entangledArmy.entangledValue is None:
                    entangledArmy.entangledArmies = []
                    continue
                if entangledArmy.tile in resolvedByTile:
                    entangledArmy.entangledArmies = []
                    continue
                resolvedByTile.add(entangledArmy.tile)
                # NEVER modify visible tile army values
                if not entangledArmy.tile.visible and entangledArmy.tile.army > 0:
                    newArmy = max(entangledArmy.tile.army - entangledArmy.entangledValue, 1)
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_resolve_entangled_armies_from_fog_properly covers a dead entangled
                    # branch whose own deposit drifted from the group's shared entangledValue (it absorbed a fog garrison belief en route: deposited
                    # 53 where entangledValue was 52). Subtracting entangledValue left a phantom +1 residue over the tile's real base. When this army
                    # over-deposited, undo exactly its own writes instead: pre-claim snapshot plus whatever was written after its claim (5,11 -> 3, not 4).
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_shouldnt_track_two_enemy_stacks_on_one_real_stack - the revert dict is
                    # shallow-inherited from the parent army on split, so it can describe the parent's writes rather than this hypothesis's claim:
                    # when the branch's net literal deposit doesn't exceed entangledValue the plain subtraction is the correct undo (a stay-clone's
                    # snapshot can read revert.army == postArmy == the inherited stack belief - restoring there kept a dead 27-stack hypothesis
                    # alive on the vacated tile and minted a second unentangled tracker for the same real stack).
                    revert = entangledArmy.fogTileReverts.get(entangledArmy.tile)
                    if (revert is not None and revert.postArmy is not None
                            and entangledArmy.entangledValue is not None
                            and revert.postArmy - revert.army > entangledArmy.entangledValue):
                        newArmy = max(1, revert.army + (entangledArmy.tile.army - revert.postArmy))
                    logbook.info(
                        f"    updating entangled army tile {entangledArmy.toString()} from army {entangledArmy.tile.army} to {newArmy}")
                    entangledArmy.tile.army = newArmy
                    if not entangledArmy.tile.discovered and entangledArmy.tile.player >= 0:
                        self.reset_temp_tile_marked(entangledArmy.tile)
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_collide_entangled_and_de_entangle_multiple_armies_correctly covers an entangled army emerging while a smaller real residual remains in fog. Resolving the entanglement must leave a distinct tracker for that residual instead of only reducing the fog tile number and losing the army.
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_leave_behind_fog_armies_after_obvious_emergence_what_the_fuck covers the tile.army <= track_threshold case: a remainder that small is usually just the tile's original static garrison (e.g. enemy a2) the dead hypothesis had overwritten, not a real second stack worth a named tracker - find_new_armies would not mint on it either.
                    if newArmy > self.track_threshold:
                        residualArmy = Army(entangledArmy.tile)
                        residualArmy.value = newArmy - 1
                        residualArmy.last_seen_turn = entangledArmy.last_seen_turn
                        residualArmy.last_moved_turn = self.map.turn - 1
                        if self.log_debug:
                            logbook.info(
                                f'FOG_PATH_TRACE_SET_LAST_MOVED turn={self.map.turn} context=residual_entangled '
                                f'army={residualArmy} tile={residualArmy.tile} value={residualArmy.value} '
                                f'lastSeen={residualArmy.last_seen_turn} newLastMoved={residualArmy.last_moved_turn}')
                        if self.log_debug:
                            logbook.info(
                                f'EXPECTED_PATH_DEBUG_CALL context=residual_entangled turn={self.map.turn} army={residualArmy} '
                                f'tile={residualArmy.tile} value={residualArmy.value} tileArmy={residualArmy.tile.army} '
                                f'visible={residualArmy.tile.visible} discovered={residualArmy.tile.discovered}')
                        residualArmy.expectedPaths = ArmyTracker.get_army_expected_path(self.map, residualArmy, self.general, self.player_targets, log_debug=self.log_debug)
                        self.armies[entangledArmy.tile] = residualArmy

                entangledArmy.entangledArmies = []
            army.entangledArmies = []

    def army_could_capture(self, army, fogTargetTile):
        if army.player != fogTargetTile.player:
            return army.value > fogTargetTile.army
        return True

    def move_army_into_fog(self, army: Army, fogTargetTile: Tile, claimTile: bool = True):
        """
        Move a tracked army onto a fogged tile. When claimTile is true this updates the
        fogged tile's simulated army/player ownership; false keeps the branch as an
        internal mutually-exclusive hypothesis without materializing another land claim.
        Never flips the owner of a general tile: general captures eliminate the owner
        and are broadcast game state, not fog inference.

        @param army: the tracked army moving.
        @param fogTargetTile: the fogged tile it is believed to have moved to.
        @param claimTile: whether this hypothesis is the canonical branch that writes
            ownership/army onto the map.
        """
        self.armies.pop(army.tile, None)
        army.claimsFogTile = claimTile

        # if fogTargetTile in self.armies:
        #     army.scrapped = True
        #     return
        try:
            existingTargetFoggedArmy = self.armies[fogTargetTile]
        except KeyError:
            existingTargetFoggedArmy = None
        if existingTargetFoggedArmy is not None:
            if army in existingTargetFoggedArmy.entangledArmies:
                army.scrapped = True
                return

        if not claimTile:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
            # entangled destinations are mutually exclusive. Non-canonical branches must remain
            # available as tracker hypotheses, but writing every one into playerMap fabricates
            # one extra enemy land tile per alternative. Keep their location/value internal only.
            army.update_tile(fogTargetTile)
            self.armies[fogTargetTile] = army
            for listener in self.notify_army_moved:
                listener(army)
            return

        movingPlayer = self.map.players[army.player]

        if not fogTargetTile.visible:
            fogTargetWasNeutral = fogTargetTile.player == -1
            army.record_fog_tile_revert(fogTargetTile)
            if self.map.is_player_on_team_with(fogTargetTile.player, army.player):
                fogTargetTile.army += army.value
                if not fogTargetTile.isGeneral:
                    oldPlayer = self.map.players[fogTargetTile.player]
                    if fogTargetTile in oldPlayer.tiles:
                        oldPlayer.tiles.remove(fogTargetTile)
                    if not fogTargetTile.discovered and fogTargetTile.player != army.player:
                        fogTargetTile.isTempFogPrediction = True
                    fogTargetTile.player = army.player
                    movingPlayer.tiles.append(fogTargetTile)
            else:
                fogTargetTile.army -= army.value
                if fogTargetTile.army < 0:
                    fogTargetTile.army = 0 - fogTargetTile.army
                    # UnitTests/test_fix_armytracker_crashes.py::ArmyTrackerCrashFixTests::test_move_army_into_fog_does_not_flip_enemy_general_ownership
                    # A general tile only changes owner when its owner is eliminated, which is a
                    # broadcast game event rather than something the fog tracker has to infer; an
                    # army 'capturing' a general under fog without the owner dying is always a
                    # tracking misprediction. Leave the general owned by its real player instead of
                    # tripping the deliberate guard in the Tile.player setter (see also the
                    # matching isGeneral guard in the friendly branch above).
                    if not fogTargetTile.isGeneral:
                        oldPlayer = self.map.players[fogTargetTile.player]
                        if fogTargetTile in oldPlayer.tiles:
                            oldPlayer.tiles.remove(fogTargetTile)
                        movingPlayer.tiles.append(fogTargetTile)
                        # if not fogTargetTile.discovered and len(army.entangledArmies) == 0:
                        fogTargetTile.player = army.player
                    else:
                        logbook.error(f'move_army_into_fog: refusing to flip ownership of general tile {fogTargetTile.toString()} from p{fogTargetTile.player} to p{army.player}; a real capture would have eliminated the owner, so this army did not actually move here')
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
            # neutral tiles do not receive the pre-move army-bonus increment. When a fog move captures one
            # on a bonus turn, the post-move bonus still applies to the newly owned tile; without this the
            # tracker materializes an impossible lingering 1 while every other enemy tile has incremented.
            if fogTargetWasNeutral and self.map.is_army_bonus_turn and fogTargetTile.player == army.player:
                fogTargetTile.army += 1
            army.mark_fog_tile_revert_post(fogTargetTile)
        logbook.info(f"      fogTargetTile {fogTargetTile.toString()} updated army to {fogTargetTile.army}")
        # breaks stuff real bad. Don't really want to do this anyway.
        # Rather track the army through fog with no consideration of owning the tiles it crosses
        # fogTargetTile.player = army.player
        army.update_tile(fogTargetTile)
        army.value = fogTargetTile.army - 1
        self.armies[fogTargetTile] = army
        for listener in self.notify_army_moved:
            listener(army)

    def get_nearby_armies(self, army, armyMap=None):
        if armyMap is None:
            armyMap = self.armies
        # super fastMode depth 2 bfs effectively
        nearbyArmies = []
        for tile in army.tile.movable:
            if tile in armyMap:
                nearbyArmies.append(armyMap[tile])
            for nextTile in tile.movable:
                if nextTile != army.tile and nextTile in armyMap:
                    nearbyArmies.append(armyMap[nextTile])
        for nearbyArmy in nearbyArmies:
            logbook.info(f"Army {str(army)} had nearbyArmy {str(nearbyArmy)}")
        return nearbyArmies

    def find_new_armies(self):
        logbook.info("Finding new armies:")
        playerLargest = [None for x in range(len(self.map.players))]

        if self.map.is_army_bonus_turn:
            self.update_track_threshold()

        # don't do largest tile for now?
        # for tile in self.map.pathableTiles:
        #    if tile.player != -1 and (playerLargest[tile.player] == None or tile.army > playerLargest[tile.player].army):
        #        playerLargest[tile.player] = tile
        for player in self.map.players:
            for tile in player.tiles:
                if tile in self.fog_back_push_touched_tiles_this_turn and tile not in self.armies:
                    continue

                if tile not in self.armies and not tile.visible and (tile.isCity or tile.isGeneral):
                    continue

                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_create_net_new_armies_from_undiscovered_predicted_enemy_tiles
                # covers round-end army bonuses incrementing speculative fog-land assignments past track_threshold.
                # Those assigned values distribute unobserved army across inferred ownership; they are not evidence
                # of individual movable stacks. Invisible tiles may only mint trackers from non-speculative
                # discovered memory - movement hypotheses for already-tracked armies are handled by the fog-movement paths.
                if not tile.visible and (not tile.discovered or tile.isTempFogPrediction):
                    continue

                notOurMove = (self.lastMove is None or (tile != self.lastMove.source and tile != self.lastMove.dest))

                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_collision_backwards_into_fog -
                # a tile whose stack was already attributed a departure (delta.toTile set) cannot
                # also have GAINED armies: a positive armyDelta here is same-owner collision
                # bookkeeping noise (the enemy's 13,9->12,9 move briefly credited +81 back onto
                # the vacated source, flashing b243). Minting a tracker for it creates a phantom
                # stack on a tile whose real stack already left.
                if tile.delta.toTile is not None and tile.delta.armyDelta > 0:
                    continue

                tileNewlyMovedByEnemy = (
                    tile not in self.armies
                    and not tile.delta.gainedSight
                    and tile.player != self.map.player_index
                    and abs(tile.delta.armyDelta) > 2
                    and tile.army > 2
                    and notOurMove
                )

                isTileValidForArmy = (
                    playerLargest[tile.player] == tile
                    or tile.army > self.track_threshold
                    or tileNewlyMovedByEnemy
                )

                if isTileValidForArmy:
                    try:
                        tileArmy = self.armies[tile]
                    except KeyError:
                        tileArmy = None

                    if tileArmy is None or tileArmy.scrapped:
                        logbook.info(
                            f"{str(tile)} Discovered as Army! (tile.army {tile.army}, tile.delta {tile.delta.armyDelta}) - no fog emergence")

                        army = self.get_or_create_army_at(tile, skip_expected_path=not tile.visible and tile.isCity or tile.isGeneral)
                        if not army.visible:
                            army.value = army.tile.army - 1
                        else:
                            army.last_seen_turn = self.map.turn

                        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_add_lone_tracker_next_to_entangled_pair
                        # covers a stale predicted fog value (residue left by a nearby
                        # group's movement hypotheses) minting an INDEPENDENT tracker
                        # between that group's alternatives, so the bot counted one
                        # enemy stack twice. A static fog belief (no army delta, no
                        # newly gained sight) sitting next to a same-owner tracked fog
                        # army that out-values it is much more likely residue that
                        # belongs to that group than a second stack, so entangle the
                        # mint as another alternative instead of letting it count
                        # independently. A real second stack self-corrects on
                        # re-observation via the entangled-value mismatch path.
                        if (not tile.visible
                                and tile.delta.armyDelta == 0
                                and not tile.delta.gainedSight
                                and army.player != self.map.player_index
                                and army.player not in self.map.teammates):
                            entangleTarget: Army | None = None
                            for adjacent in tile.movable:
                                neighborArmy = self.armies.get(adjacent)
                                if (neighborArmy is None or neighborArmy is army or neighborArmy.scrapped
                                        or neighborArmy.tile.visible
                                        or neighborArmy.player != army.player):
                                    continue
                                groupValue = neighborArmy.value
                                for entangledMember in neighborArmy.entangledArmies:
                                    groupValue = max(groupValue, entangledMember.value)
                                if army.value < groupValue:
                                    entangleTarget = neighborArmy
                                    break
                            if entangleTarget is not None:
                                groupMembers = [entangleTarget] + list(entangleTarget.entangledArmies)
                                if entangleTarget.entangledValue is None:
                                    entangleTarget.entangledValue = entangleTarget.value
                                for member in groupMembers:
                                    if member.entangledValue is None:
                                        member.entangledValue = member.value
                                    member.entangledArmies.append(army)
                                army.entangledArmies.extend(groupMembers)
                                army.entangledValue = entangleTarget.entangledValue
                                logbook.info(
                                    f'minted army {str(army)} on stale-looking fog tile {str(tile)} was adjacent to '
                                    f'tracked army {str(entangleTarget)} with a larger claim - entangling it as '
                                    f'another alternative instead of counting it independently')

                # if tile WAS bordered by fog find the closest fog army and remove it (not tile.visible or tile.delta.gainedSight)

    def _should_weight_large_first_emergence(self, player: Player) -> bool:
        """Whether this is the first emergence from a large opponent who already owned a real city."""
        return (player.cityCount > 1
                and player.tileCount > 60
                and len(self.uneliminated_emergence_events[player.index]) == 0
                and len(self.unrecaptured_emergence_events[player.index]) <= 1
                and player.index not in self.large_first_emergence_weighted_players)

    def _can_traverse_large_first_emergence_fog(self, player: int, tile: Tile, allowUndiscoveredObstacles: bool) -> bool:
        """Return whether a first-emergence flood can path through tile into unknown fog.

        Fog means ownership uncertainty, not never-scouted terrain: a tile whose
        terrain was discovered earlier can still have been captured while out of
        vision. Visible land only connects the flood when it is currently owned by
        the emerging player; other visible ownership is certain present-turn
        blockage. Hidden last-known ownership is deliberately not a blocker here
        because this is weighting evidence, not a hard elimination.
        """
        if tile.isMountain:
            return False
        if tile.isNotPathable and not (allowUndiscoveredObstacles and tile.isUndiscoveredObstacle):
            return False
        if tile.visible and tile.player != player:
            return False
        return True

    def _weight_large_first_emergence_fog(self, player: Player, emergedTile: Tile, armyEmergenceValue: float) -> None:
        """Weight the tile-count-sized fog mass behind a large opponent's first emergence.

        Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center -
        a 100+ tile opponent cannot plausibly have its general in the small visible
        pocket at the emergence frontier. The first-emergence evidence therefore has
        to cover the opponent-tile-count-sized hidden mass and peak away from the
        frontier, in the interior of that mass, instead of peaking adjacent to the
        army that happened to become visible.
        """
        visibleOwnedTiles = 0
        for tile in self.map.tiles_by_index:
            if tile.player == player.index and tile.visible:
                visibleOwnedTiles += 1

        hiddenTileCount = max(1, player.tileCount - visibleOwnedTiles)
        targetTileCount = int(hiddenTileCount * 1.2) + 1

        def run_fog_bfs(allowUndiscoveredObstacles: bool) -> tuple[dict[Tile, int], list[Tile]]:
            """Collect the nearest hidden targetTileCount tiles, optionally pathing through capturable fog obstacles."""
            bfsDistances: dict[Tile, int] = {emergedTile: 0}
            queue: deque[Tile] = deque([emergedTile])
            bfsSelectedTiles: list[Tile] = []
            while len(queue) > 0 and len(bfsSelectedTiles) < targetTileCount:
                tile = queue.popleft()
                if (tile != emergedTile
                        and not tile.visible
                        and not tile.isNotPathable):
                    bfsSelectedTiles.append(tile)

                if len(bfsSelectedTiles) >= targetTileCount:
                    break

                # tile.movable is shuffled for normal pathing noise; this budgeted
                # BFS is evidence construction and must select the same boundary
                # tiles every turn/process for deterministic prediction state.
                for neighbor in sorted(tile.movable, key=lambda movableTile: movableTile.tile_index):
                    if neighbor in bfsDistances:
                        continue
                    if not self._can_traverse_large_first_emergence_fog(player.index, neighbor, allowUndiscoveredObstacles):
                        continue
                    bfsDistances[neighbor] = bfsDistances[tile] + 1
                    queue.append(neighbor)
            return bfsDistances, bfsSelectedTiles

        distances, selectedTiles = run_fog_bfs(False)
        if len(selectedTiles) < targetTileCount and player.cityCount > 1:
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
            # cityCount includes the general, so cityCount>1 proves this opponent has
            # already captured through at least one city wall. When ordinary fog cannot
            # supply their scoreboard tile count, the first-emergence mass must be
            # allowed through undiscovered obstacles (capturable cities in fog) or the
            # far side of the wall is incorrectly treated as impossible.
            relaxedDistances, relaxedSelectedTiles = run_fog_bfs(True)
            if len(relaxedSelectedTiles) > len(selectedTiles):
                distances = relaxedDistances
                selectedTiles = relaxedSelectedTiles

        if len(selectedTiles) == 0:
            self.large_first_emergence_weighted_players.add(player.index)
            self.large_first_emergence_weighted_turns[player.index] = self.map.turn
            return

        maxDepth = max(distances[tile] for tile in selectedTiles)
        preferredInteriorDepth = max(1, int(maxDepth * 0.8))
        maxWeight = max(20.0, armyEmergenceValue * 3.0)

        interiorDx = 0
        interiorDy = 0
        moveDx = 0
        moveDy = 0
        if emergedTile.delta.toTile is not None:
            moveDx = emergedTile.delta.toTile.x - emergedTile.x
            moveDy = emergedTile.delta.toTile.y - emergedTile.y
        elif emergedTile.delta.fromTile is not None:
            moveDx = emergedTile.x - emergedTile.delta.fromTile.x
            moveDy = emergedTile.y - emergedTile.delta.fromTile.y
        if moveDx != 0 or moveDy != 0:
            interiorDx = 0 if moveDx == 0 else (-1 if moveDx > 0 else 1)
            interiorDy = 0 if moveDy == 0 else (-1 if moveDy > 0 else 1)
        directionScale = max(2, maxDepth // 3)

        for tile in selectedTiles:
            depth = distances[tile]
            interiorWeight = min(1.0, depth / preferredInteriorDepth) ** 3
            weight = maxWeight * interiorWeight
            if interiorDx != 0 or interiorDy != 0:
                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
                # the hidden territory behind a first large emergence is on the
                # opposite side of the visible tile it attacked into. This is only a
                # weighting tilt (never an elimination), but without it the flood is
                # radial and can prefer the wrong side of the visible frontier merely
                # because that side is equally deep in BFS distance.
                projection = (tile.x - emergedTile.x) * interiorDx + (tile.y - emergedTile.y) * interiorDy
                directionRatio = max(-1.0, min(1.0, projection / directionScale))
                weight *= max(0.25, 1.0 + 0.5 * directionRatio)
            self.emergenceLocationMap[player.index][tile] += max(0.0, weight)

        self.large_first_emergence_weighted_players.add(player.index)
        self.large_first_emergence_weighted_turns[player.index] = self.map.turn

    def new_army_emerged(self, emergedTile: Tile, armyEmergenceValue: float, emergingPlayer: int = -1, distance: int | None = None):
        """
        when an army can't be resolved to coming from the fog from a known source, this method gets called to track its emergence location.
        @param emergedTile:
        @param armyEmergenceValue:
        @return:
        """

        if emergedTile.player == self.map.player_index or emergedTile.player in self.map.teammates:
            return

        if emergingPlayer == -1:
            emergingPlayer = emergedTile.player
            if emergingPlayer == -1:
                raise AssertionError('neutral army emergence...?')

        self.unrecaptured_emergence_events[emergingPlayer].add(emergedTile)

        # largest = [0]
        # largestTile = [None]

        if not self.has_perfect_information_of_player_cities_and_general(emergingPlayer):
            if distance is None:
                distance = max(10, self.min_spawn_distance) + 1
                if self.map.turn < 300:
                    distance = max(distance, int(self.map.turn / 4))
                else:
                    distance = 75

            armyEmergenceValue = 2 + (armyEmergenceValue ** 0.75)

            if armyEmergenceValue > 10:
                armyEmergenceValue = 10

            armyEmergenceScaledToTurns = 5 * armyEmergenceValue / (5 + self.map.turn // 25)

            logbook.info(f"running new_army_emerged for tile {str(emergedTile)} with emValueScaled {armyEmergenceScaledToTurns:.2f}, distance {distance}")

            # bannedTiles, connectedTiles, pathToUnelim = self.get_fog_connected_based_on_emergences(emergingPlayer, predictedGeneralLocation=None, additionalRequiredTiles=[emergedTile])

            player = self.map.players[emergingPlayer]
            useLargeFirstEmergenceWeighting = self._should_weight_large_first_emergence(player)
            if useLargeFirstEmergenceWeighting:
                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
                # a first emergence from a large city-owning opponent must use its
                # pre-first-city expansion evidence before the tile-count flood, so
                # impossible isolated pockets do not survive merely because they sit
                # beside the visible emergence.
                self.limit_player_spawn_by_initial_expansion(player)
                self._weight_large_first_emergence_fog(player, emergedTile, armyEmergenceValue)
            else:
                distancePlateau = max(1, min(distance - 1, 5))

                def foreachFunc(tile, dist):
                    if not tile.discovered:
                        distCapped = max(distancePlateau, dist)
                        emergeValue = distancePlateau * armyEmergenceScaledToTurns // distCapped
                        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_swap_ffa_predictions_to_enemy_land:
                        # attribute the flood to emergingPlayer (the tracked army owner),
                        # not emergedTile.player - the tile's current owner can be a
                        # temp-fog guess, which would pollute another player's matrix.
                        self.emergenceLocationMap[emergingPlayer][tile] += max(1, emergeValue)
                    visibleOrDiscNeut = (tile.was_visible_last_turn() or (tile.discoveredAsNeutral and self.map.turn <= 100))
                    return (tile.isObstacle or visibleOrDiscNeut) and tile != emergedTile

                breadth_first_foreach_dist(self.map, [emergedTile], distance, foreachFunc, bypassDefaultSkip=True)

            if len(self.uneliminated_emergence_events[emergingPlayer]) < 8:
                logbook.info(f'new_army_emerged calling limit_gen_position_from_emergence because less than 8 so far')
                self.limit_gen_position_from_emergence(self.map.players[emergingPlayer], emergedTile, emergenceAmount=armyEmergenceValue)

        for handler in self.notify_unresolved_army_emerged:
            handler(emergedTile)

    def tile_discovered_neutral(self, neutralTile: Tile):
        logbook.info(f"running tile_discovered_neutral for tile {neutralTile.toString()}")

        # then reset bad predictions that went into the fog from this tile
        self.drop_incorrect_player_fog_around(neutralTile, neutralTile.delta.oldOwner)

    def is_friendly_team(self, p1: int, p2: int) -> bool:
        if p1 == p2:
            return True
        if p1 < 0 or p2 < 0:
            return False
        if self.map.teams is not None and self.map.teams[p1] == self.map.teams[p2]:
            return True
        return False

    def is_enemy_team(self, p1: int, p2: int) -> bool:
        if p1 == p2:
            return False
        if p1 < 0 or p2 < 0:
            return False
        if self.map.teams is not None and self.map.teams[p1] != self.map.teams[p2]:
            return True
        return False

    def notify_seen_player_tile(self, tile: Tile):
        self._flipped_tiles.add(tile)
        self._record_general_land_evidence(tile)

    def _record_general_land_evidence(self, tile: Tile) -> None:
        """
        Record one actual enemy-land observation for FFA general placement. Only
        discovered/visible, non-temporary enemy-owned tiles count; the first
        observation freezes the owner's scoreboard tile count into the evidence
        weight (1/max(1, tileCount)) and marks witnessed player-to-player transfers
        (including observed general trades and dead/captured old owners) as
        transferred so they carry zero positional weight. Regained vision whose
        remembered old owner changed while unseen is NOT a witnessed transfer: the
        old owner must have been visible last turn or be dead/captured.
        Tests: UnitTests/test_FfaGeneralPlacement.py
        """
        if not FfaGeneralPlacement.is_original_ffa(self.map):
            return
        playerIndex = tile.player
        if playerIndex < 0 or playerIndex == self.map.player_index:
            return
        if self.map.is_player_on_team_with(playerIndex, self.map.player_index):
            return
        if tile.isTempFogPrediction:
            return
        if not (tile.visible or tile.delta.gainedSight or tile.delta.discovered):
            return

        if tile.delta.discoveredExGeneralCity:
            # A city discovered to be an ex-general location is a confirmed
            # former-general anchor; persist it so resumed games keep the exclusion.
            self.ffa_general_placement.ex_general_blockers.add(tile)

        evidence = self.ffa_general_land_evidence[playerIndex]
        existing = evidence.get(tile)
        if existing is not None:
            # Tests/test_FfaGeneralPlacement.py::FfaGeneralPlacementTests.test_transfer_marking_busts_evidence_cache:
            # flipping transferred changes the evidence weight, so the revision
            # must bump or the placement cache keeps the stale centroid.
            if not existing.transferred and self._is_witnessed_land_transfer(tile):
                existing.transferred = True
                self.ffa_land_evidence_revision += 1
            return
        evidence[tile] = GeneralLandEvidence(
            tile=tile,
            first_seen_turn=self.map.turn,
            player_tile_count=self.map.players[playerIndex].tileCount,
            transferred=self._is_witnessed_land_transfer(tile))
        self.ffa_land_evidence_revision += 1

    def _is_witnessed_land_transfer(self, tile: Tile) -> bool:
        """
        Return True when this enemy-owned tile provably changed hands in an observed
        player-to-player transfer: the previous owner was a different living-index
        player AND we either saw the tile last turn, the old owner is dead/captured,
        or the flip is part of an observed general trade this turn.
        """
        oldOwner = tile.delta.oldOwner
        if oldOwner < 0 or oldOwner == tile.player:
            return False
        if oldOwner in self.map.traded_players_this_turn and tile.player in self.map.traded_players_this_turn:
            return True
        if tile.was_visible_last_turn():
            return True
        if 0 <= oldOwner < len(self.map.players):
            oldPlayer = self.map.players[oldOwner]
            if oldPlayer.dead or oldPlayer.capturedBy is not None:
                return True
        return False

    def _finalize_general_land_evidence_transfers(self) -> None:
        """
        Second-chance transfer marking run inside the flipped-tile scan, after all
        map-update event handlers (including player captures) have fired, so dead /
        capturedBy state is authoritative even when notify_seen_player_tile ran
        before the capture was processed. Also creates records for flipped enemy
        tiles the per-tile hook skipped.
        Tests: UnitTests/test_FfaGeneralPlacement.py
        """
        if not FfaGeneralPlacement.is_original_ffa(self.map):
            return
        for tile in self._flipped_tiles:
            playerIndex = tile.player
            if playerIndex < 0 or playerIndex == self.map.player_index:
                continue
            if self.map.is_player_on_team_with(playerIndex, self.map.player_index):
                continue
            if tile.isTempFogPrediction:
                continue
            if tile.delta.oldOwner < 0 or tile.delta.oldOwner == playerIndex:
                continue
            if not self._is_witnessed_land_transfer(tile):
                continue
            evidence = self.ffa_general_land_evidence[playerIndex]
            existing = evidence.get(tile)
            if existing is None:
                evidence[tile] = GeneralLandEvidence(
                    tile=tile,
                    first_seen_turn=self.map.turn,
                    player_tile_count=self.map.players[playerIndex].tileCount,
                    transferred=True)
                self.ffa_land_evidence_revision += 1
            elif not existing.transferred:
                # Same cache-bust requirement as _record_general_land_evidence:
                # a late dead/captured-owner finalize still changes the weight.
                existing.transferred = True
                self.ffa_land_evidence_revision += 1

    def handle_general_trade(self, trade: GeneralTrade) -> None:
        """
        Rebuilds army-tracker state for a mutual general capture (general
        trade) detected by MapBase.update: scraps every tracked army belonging
        to either traded player (their owners/amounts are all stale after the
        atomic land swap), collapses the opponent's valid general positions to
        the now-known new enemy general, and clears pending flip events so the
        bulk transfer is not misclassified as moves/combat.
        Tests: Tests/test_GeneralTrade.py test_sim__general_trade__bot_fog_state.
        @param trade: the GeneralTrade detected on this turn's map update.
        """
        tradedPlayers = (trade.player, trade.opponent)
        isSelfTrade = trade.player == self.map.player_index or trade.opponent == self.map.player_index

        if isSelfTrade:
            for army in list(self.armies.values()):
                if army.tile is None:
                    continue
                if army.tile.player in tradedPlayers or army.tile.delta.oldOwner in tradedPlayers:
                    # discard stale fog-prediction reverts BEFORE scrapping so
                    # they cannot revert the map-repaired trade tiles back to
                    # guesses
                    army.fogTileReverts = {}
                    self.scrap_army(army, scrapEntangled=True)
        else:
            # Tests: Tests/test_FfaGeneralTrade.py - an OBSERVED trade must
            # PRESERVE the pair's tracked fog armies: remap each army's owner
            # and scale its remembered value (raw=value+1, halved then -1;
            # visible armies take the authoritative current tile.army-1) and
            # transform its fog-prediction reverts the same way. Scrapping
            # would destroy real spatial knowledge the server just told us
            # exchanged hands.
            self._transform_observer_traded_armies(trade)
            # every piece of player-indexed territorial/spatial knowledge
            # transfers wholesale between the pair (historical tiles
            # included); behavioral identity stays with the real player.
            self._swap_traded_player_state(trade.player, trade.opponent)
            self._swap_traded_player_misc(trade.player, trade.opponent)
            # Tests: Tests/test_FfaGeneralTrade.py - after the state swap,
            # collapse each pair member's candidate positions to a singleton
            # when their (swapped) general is concretely known.
            for playerIdx in tradedPlayers:
                knownGen = self.map.generals[playerIdx]
                if knownGen is not None and knownGen.isGeneral:
                    validPositions = self.valid_general_positions_by_player[playerIdx]
                    validPositions.raw[:] = [False] * len(validPositions.raw)
                    validPositions.add(knownGen)
            return

        # Tests: Tests/test_GeneralTrade.py + Tests/test_FfaGeneralTrade.py -
        # for a self trade the WHOLE historical sets exchange too (our former
        # land is now the opponent's recorded history and vice versa), then
        # the now-known new enemy general collapses to a singleton.
        self._swap_traded_player_state(trade.player, trade.opponent)
        for playerIdx in tradedPlayers:
            playerGen = self.map.generals[playerIdx]
            validPositions = self.valid_general_positions_by_player[playerIdx]
            if playerGen is not None and playerGen.isGeneral:
                validPositions.raw[:] = [False] * len(validPositions.raw)
                validPositions.add(playerGen)

    def _swap_traded_player_state(self, pA: int, pB: int) -> None:
        """
        Exchanges every player-indexed territorial/spatial field between the
        two traded players: seen/visible tile sets, emergence event records,
        connector/connected sets, emergence location maps, valid general
        positions, tiles-ever-owned history, and expansion counts. Behavioral
        identity (aggression, launch timings) stays with the real player.
        Tests: Tests/test_FfaGeneralTrade.py test_map__ffa_trade__tracker_object_identities_swap.
        """
        # tuple-swap every spatial field at once
        self.valid_general_positions_by_player[pA], self.valid_general_positions_by_player[pB] = (
            self.valid_general_positions_by_player[pB], self.valid_general_positions_by_player[pA])
        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_general_trade_swaps_spawn_fairness_matrices - keep per-player fairness weights aligned with swapped territorial state.
        self.spawn_fairness_weights_by_player[pA], self.spawn_fairness_weights_by_player[pB] = (
            self.spawn_fairness_weights_by_player[pB], self.spawn_fairness_weights_by_player[pA])
        self.tiles_ever_owned_by_player[pA], self.tiles_ever_owned_by_player[pB] = (
            self.tiles_ever_owned_by_player[pB], self.tiles_ever_owned_by_player[pA])
        self.seen_tiles_by_player[pA], self.seen_tiles_by_player[pB] = (
            self.seen_tiles_by_player[pB], self.seen_tiles_by_player[pA])
        self.visible_tiles_by_player[pA], self.visible_tiles_by_player[pB] = (
            self.visible_tiles_by_player[pB], self.visible_tiles_by_player[pA])
        self.seen_player_lookup[pA], self.seen_player_lookup[pB] = (
            self.seen_player_lookup[pB], self.seen_player_lookup[pA])
        self.uneliminated_emergence_events[pA], self.uneliminated_emergence_events[pB] = (
            self.uneliminated_emergence_events[pB], self.uneliminated_emergence_events[pA])
        self.unrecaptured_emergence_events[pA], self.unrecaptured_emergence_events[pB] = (
            self.unrecaptured_emergence_events[pB], self.unrecaptured_emergence_events[pA])
        self.emergence_distance_sums_by_player[pA], self.emergence_distance_sums_by_player[pB] = (
            self.emergence_distance_sums_by_player[pB], self.emergence_distance_sums_by_player[pA])
        self.uneliminated_emergence_event_city_perfect_info[pA], self.uneliminated_emergence_event_city_perfect_info[pB] = (
            self.uneliminated_emergence_event_city_perfect_info[pB], self.uneliminated_emergence_event_city_perfect_info[pA])
        self.discovered_enemy_land_connector_tiles[pA], self.discovered_enemy_land_connector_tiles[pB] = (
            self.discovered_enemy_land_connector_tiles[pB], self.discovered_enemy_land_connector_tiles[pA])
        self.connectedByPlayer[pA], self.connectedByPlayer[pB] = (
            self.connectedByPlayer[pB], self.connectedByPlayer[pA])
        self.coreConnectedByPlayer[pA], self.coreConnectedByPlayer[pB] = (
            self.coreConnectedByPlayer[pB], self.coreConnectedByPlayer[pA])
        self.player_connected_tiles[pA], self.player_connected_tiles[pB] = (
            self.player_connected_tiles[pB], self.player_connected_tiles[pA])
        self.unconnectable_tiles[pA], self.unconnectable_tiles[pB] = (
            self.unconnectable_tiles[pB], self.unconnectable_tiles[pA])
        self.fog_disproved_tiles_by_player[pA], self.fog_disproved_tiles_by_player[pB] = (
            self.fog_disproved_tiles_by_player[pB], self.fog_disproved_tiles_by_player[pA])
        self.emergenceLocationMap[pA], self.emergenceLocationMap[pB] = (
            self.emergenceLocationMap[pB], self.emergenceLocationMap[pA])
        self.initial_expansion_tile_counts[pA], self.initial_expansion_tile_counts[pB] = (
            self.initial_expansion_tile_counts[pB], self.initial_expansion_tile_counts[pA])
        self.initial_expansion_tile_count_turns[pA], self.initial_expansion_tile_count_turns[pB] = (
            self.initial_expansion_tile_count_turns[pB], self.initial_expansion_tile_count_turns[pA])
        self.first25_annihilated_army_by_player[pA], self.first25_annihilated_army_by_player[pB] = (
            self.first25_annihilated_army_by_player[pB], self.first25_annihilated_army_by_player[pA])
        largeA = pA in self.large_first_emergence_weighted_players
        largeB = pB in self.large_first_emergence_weighted_players
        if largeA:
            self.large_first_emergence_weighted_players.remove(pA)
        if largeB:
            self.large_first_emergence_weighted_players.remove(pB)
        if largeB:
            self.large_first_emergence_weighted_players.add(pA)
        if largeA:
            self.large_first_emergence_weighted_players.add(pB)
        turnA = self.large_first_emergence_weighted_turns.pop(pA, None)
        turnB = self.large_first_emergence_weighted_turns.pop(pB, None)
        if turnB is not None:
            self.large_first_emergence_weighted_turns[pA] = turnB
        if turnA is not None:
            self.large_first_emergence_weighted_turns[pB] = turnA
        # FFA placement: observed-land evidence is player-indexed spatial knowledge
        # and swaps with the rest; the placement cache must recompute against the
        # swapped candidate matrices. Tests: UnitTests/test_FfaGeneralPlacement.py
        # test_general_trade_swaps_placement_state.
        self.ffa_general_land_evidence[pA], self.ffa_general_land_evidence[pB] = (
            self.ffa_general_land_evidence[pB], self.ffa_general_land_evidence[pA])
        self.ffa_general_placement.invalidate()

    def _transform_observer_traded_armies(self, trade: GeneralTrade) -> None:
        """
        Transforms tracked armies belonging to an OBSERVED traded pair in
        place (never scrapped - the bulk swap is real information). Walks
        EVERY army plus all reachable entangledArmies refs as a worklist so
        each army object is processed exactly once, independently (cycles in
        the entanglement graph are handled by the seen-id set). Only armies
        whose own .player belongs to the pair are transformed - a third
        party's army sitting on traded land is NOT theirs. Per army: remap
        .player between the pair; scale remembered .value (raw-1 convention:
        ceil((value+1)/2)-1) for fog armies, or the authoritative current
        tile.army-1 for visible ones; scale its own .entangledValue once the
        same way; and rewrite its FogTileRevert entries only when the
        revert's owner belongs to the pair - pair-owned reverts on
        authoritatively repaired tiles are dropped (they'd undo the swap),
        pair-owned reverts elsewhere get owner+halved-army, and unrelated
        players' reverts are left completely alone.
        Tests: Tests/test_FfaGeneralTrade.py
        """
        pA, pB = trade.player, trade.opponent
        traded = (pA, pB)
        seen: typing.Set[int] = set()
        worklist: typing.List[Army] = list(self.armies.values())

        def remapPlayer(playerIdx: int) -> int:
            """Returns the swapped owner for a traded-pair index."""
            if playerIdx == pA:
                return pB
            if playerIdx == pB:
                return pA
            return playerIdx

        while worklist:
            army = worklist.pop()
            if id(army) in seen:
                continue
            seen.add(id(army))
            # reach every entangled ref exactly once
            worklist.extend(army.entangledArmies)
            if army.tile is None:
                continue
            if army.player not in traded:
                continue
            army.player = remapPlayer(army.player)
            # general tiles aren't halved (unhalved capture leftover), so a
            # fog army parked on one keeps an estimate, not a halved value
            if army.tile.isGeneral:
                army.value = max(0, army.tile.army - 1)
            elif army.tile.visible:
                army.value = max(0, army.tile.army - 1)
            else:
                army.value = max(0, (army.value + 2) // 2 - 1)
            if army.entangledValue is not None:
                army.entangledValue = max(0, (army.entangledValue + 2) // 2 - 1)
            for revertTile, revert in list(army.fogTileReverts.items()):
                if revert.player in traded:
                    # a pair-owned revert on an authoritatively repaired tile
                    # would undo the server swap - drop it
                    del army.fogTileReverts[revertTile]
                else:
                    continue  # unrelated player's revert: leave untouched

    def _swap_traded_player_misc(self, pA: int, pB: int) -> None:
        """
        Swaps the remaining per-player bookkeeping for a traded pair:
        should_recalc flags force a rebuild on both sides, and
        players_with_incorrect_tile_predictions remaps membership so stale
        prediction flags follow the player who now owns that territory.
        Tests: Tests/test_FfaGeneralTrade.py
        """
        self.should_recalc_fog_land_by_player[pA] = True
        self.should_recalc_fog_land_by_player[pB] = True
        newIncorrect: typing.Set[int] = set()
        for idx in self.players_with_incorrect_tile_predictions:
            if idx == pA:
                newIncorrect.add(pB)
            elif idx == pB:
                newIncorrect.add(pA)
            else:
                newIncorrect.add(idx)
        self.players_with_incorrect_tile_predictions = newIncorrect

    def notify_concrete_emergence(self, maxDist: int, emergingTile: Tile, confidentFromGeneral: bool, player: int) -> None:
        """
        Handles an emergence notification from the OpponentTracker: limits the
        ATTRIBUTED emerging player's possible general positions to within
        `maxDist` of the tile the emergence happened at.

        The attributed player is carried through from the event rather than
        derived from the tile's current owner, because the owner may have
        changed since the emergence was generated (e.g. captures or a
        general trade) - see Tests/test_GeneralTrade.py.

        @param maxDist: max distance the emerging player's general could be from the tile.
        @param emergingTile: the tile the emergence occurred at.
        @param confidentFromGeneral: whether the bound is certain (team has no unknown cities).
        @param player: the attributed emerging player index.
        """
        self.unrecaptured_emergence_events[player].add(emergingTile)
        self._limit_general_position_to_within_tile_and_distance(player, emergingTile, maxDist, alsoIncreaseEmergence=False, skipIfLongerThanExisting=True, overrideCityPerfectInfo=confidentFromGeneral)
        if confidentFromGeneral:
            for tile in self.map.get_all_tiles():
                self.emergenceLocationMap[player][tile] /= 5.0

        skipLocalEmergenceFlood = self.large_first_emergence_weighted_turns.get(player, -1) == self.map.turn
        if not skipLocalEmergenceFlood:
            incTiles = []

            def foreachFunc(curTile: Tile, dist: int):
                if dist == 0:
                    return
                incTiles.append((curTile, dist))

                return curTile.visible and curTile != emergingTile

            breadth_first_foreach_dist(self.map, [emergingTile], maxDepth=maxDist, foreachFunc=foreachFunc)

            if len(incTiles) == 0:
                incAmount = 20
            else:
                incAmount = 500 / len(incTiles)

            for incTile, dist in incTiles:
                self.emergenceLocationMap[player][incTile] += incAmount
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
        # when the first large-emergence tile-count flood ran this same turn, the
        # concrete-emergence local flood must not overwrite it with a small radius
        # hotspot next to the visible frontier army.

    def find_fog_source(
            self, armyPlayer: int, tile: Tile, delta: int | None = None, depthLimit: int | None = None, *,
            allowContradictedTrail: bool = False, excludedSourceTiles: set[Tile] | None = None
    ) -> Path | None:
        """
        Looks for a fog source to this tile that produces the provided (positive) delta, or if none provided, the
        (positive) delta from the tile this turn.
        @param tile:
        @param delta:
        @param allowContradictedTrail: relaxed first pass that may route through just-revealed
            visible tiles (counted via visibleDist); a contradicted trail is vetoed by the caller
            and retried strict.
        @param excludedSourceTiles: strict-mode ban on fog source tiles already presumed by a
            rejected first-pass route, so the retry cannot wrap around and reuse the same stacks.
        @return:
        """
        if delta is None:
            delta = abs(tile.delta.armyDelta)

        armyPlayerObj = self.map.players[armyPlayer]
        standingArmy = armyPlayerObj.standingArmy

        if depthLimit is None:
            depthLimit = self.min_spawn_distance

            if self.map.turn > 75:
                depthLimit += 15

        missingCities = max(0, armyPlayerObj.cityCount - 1 - len(where(armyPlayerObj.cities, lambda c: c.discovered)))

        allowVisionlessObstaclesAndCities = False
        candidates = where(tile.movable,
                     lambda adj: not adj.isNotPathable and adj.was_not_visible_last_turn())

        wasDiscoveredEnemyTile = tile.delta.oldOwner == -1 and tile.delta.gainedSight
        maxVisibleTrailArmy = 2 if self.map.cycleTurn <= 5 else 1

        prioritizeCityWallSource = self.detect_army_likely_breached_wall(armyPlayer, tile, delta)

        emergenceMap = self.emergenceLocationMap[armyPlayer]
        tilesEverOwned = self.tiles_ever_owned_by_player[armyPlayer]
        validGenPositions = self.valid_general_positions_by_player[armyPlayer]

        if missingCities > 0 and excludedSourceTiles is None:
            logbook.info(f"        For new army at tile {str(tile)}, checking for undiscovered city emergence")
            allowVisionlessObstaclesAndCities = True
        elif len(candidates) == 0:
            logbook.info(f"        For new army at tile {str(tile)} there were no adjacent fogBois and no missing cities, give up...?")
            return None

        def valFunc(
                thisTile: Tile,
                prioObject
        ):
            (distWeighted, dist, visibleDist, negArmy, turnsNegative, citiesConverted, negBonusScore, consecUndisc, meetsCriteria) = prioObject
            if dist == 0:
                return None

            if citiesConverted > missingCities:
                return None

            if not meetsCriteria:
                return None

            val = 0
            if negArmy > 3 * dist + 3:
                val = -10000 - negArmy * 10
            elif negArmy > 0:
                val = -5000 - negArmy * 10
            # elif negArmy > 10:
            #     val = -10000 - negArmy
            else:
                val = negArmy * 10

            if self.is_friendly_team(thisTile.player, armyPlayer) and thisTile.army > 8:
                negMhArmy = negArmy + thisTile.army // 2
                if negMhArmy > 3 * dist + 3:
                    moveHalfVal = -10000 - negMhArmy * 10
                elif negMhArmy > 0:
                    moveHalfVal = -5000 - negMhArmy * 10
                else:
                    moveHalfVal = negMhArmy * 10
                if moveHalfVal > val:
                    logbook.info(
                        f"using moveHalfVal {moveHalfVal:.1f} over val {val:.1f} for tile {str(thisTile)} turn {self.map.turn}")
                    val = moveHalfVal
            elif not thisTile.discovered:
                undiscValOffset = 3 - 3 / max(1.0, self.emergenceLocationMap[armyPlayer][thisTile])
                logbook.debug(f'new val @ {str(thisTile)} val {val:.3f}, negArmy {negArmy}, undiscValOffset {undiscValOffset:.3f}, negBonusScore {negBonusScore}')
                val += undiscValOffset

            # closest path value to the actual army value. Fake tuple for logging.
            # 2*abs for making it 3x improvement on the way to the right path, and 1x unemprovement for larger armies than the found tile
            # negative weighting on dist to try to optimize for shorter paths instead of exact
            bonus = max(0, 0 - negBonusScore)
            bonusPts = bonus ** 0.25 - 1
            combined = val - citiesConverted * 10 - dist + bonusPts
            logbook.debug(f'       val {combined:.2f} @ {str(thisTile)} val {val:.3f}, negBonusScore {negBonusScore}, bonusPts {bonusPts:.3f}, negArmy {negArmy}, dist {dist}')
            return combined, -citiesConverted, -visibleDist

        # if (0-negArmy) - dist*2 < tile.army:
        #    return (0-negArmy)
        # return -1

        def prioFunc(
                nextTile: Tile,
                prioObject
        ):
            (distWeighted, dist, visibleDist, negArmy, turnsNeg, citiesConverted, negBonusScore, consecutiveUndiscovered, meetsCriteria) = prioObject
            try:
                theArmy = self.armies[nextTile]
            except KeyError:
                theArmy = None
            if theArmy is not None:
                consecutiveUndiscovered = 0
                if self.is_friendly_team(theArmy.player, armyPlayer):
                    negArmy -= theArmy.value
                else:
                    negArmy += theArmy.value
            elif nextTile.isUndiscoveredObstacle or (not nextTile.visible and nextTile.isCostlyNeutralCity):
                citiesConverted += 1
                if citiesConverted > missingCities:
                    return None

                undiscVal = self.emergenceLocationMap[armyPlayer][nextTile]

                if nextTile.discovered:
                    negBonusScore -= 5

                if prioritizeCityWallSource:
                    if nextTile.isUndiscoveredObstacle:
                        negBonusScore -= undiscVal
                        negBonusScore += self.map.get_distance_between(self.general, nextTile) * 5
                        for t in nextTile.movable:
                            if not self.map.is_tile_on_team_with(t, armyPlayer) and t.visible and not t.isObstacle:
                                negBonusScore += 1
                    else:
                        negBonusScore -= undiscVal
                    dist += 1  # try to deprioritize these with high distance...?
                else:
                    if nextTile.isUndiscoveredObstacle:
                        negBonusScore += 150 / (undiscVal + 1)
                    else:
                        negBonusScore += 150 / (undiscVal + 1)

                    dist += 5  # try to deprioritize these with high distance...?

                consecutiveUndiscovered += 1
            else:
                if not nextTile.discovered:
                    consecutiveUndiscovered += 1
                    undiscVal = emergenceMap[nextTile]
                    negBonusScore -= undiscVal
                    # if nextTile.player == -1:
                    #     if undiscVal > 0:
                    #         emergenceLocalityBonusArmy = max(1, round(undiscVal ** 0.25 - 1))
                    #         negArmy -= emergenceLocalityBonusArmy
                else:
                    consecutiveUndiscovered = 0
                if self.is_friendly_team(nextTile.player, armyPlayer):
                    negArmy -= nextTile.army - 1
                elif nextTile.discovered:
                    negArmy += nextTile.army + 1

            if not meetsCriteria and not nextTile.was_visible_last_turn():
                meetsCriteria = nextTile in tilesEverOwned or nextTile in validGenPositions or theArmy is not None

            if negArmy <= 0:
                turnsNeg += 1
            dist += 1
            if allowContradictedTrail and nextTile.visible and nextTile.delta.gainedSight:
                visibleDist += 1
            return dist * citiesConverted, dist, visibleDist, negArmy, turnsNeg, citiesConverted, negBonusScore, consecutiveUndiscovered, meetsCriteria

        def fogSkipFunc(
                nextTile: Tile,
                prioObject
        ):
            if prioObject is None or (excludedSourceTiles is not None and nextTile in excludedSourceTiles):
                return True

            (distWeighted, dist, visibleDist, negArmy, turnsNegative, citiesConverted, negBonusScore, consecutiveUndiscovered, meetsCriteria) = prioObject
            if citiesConverted > missingCities:
                return True

            if nextTile.isGeneral and not nextTile.player == armyPlayer:
                return True

            # logbook.info("nextTile {}: negArmy {}".format(nextTile.toString(), negArmy))
            return (
                    False
                    # UnitTests/test_ArmyTrackerEmergence.py::ArmyTrackerEmergenceDepthTests.test_fog_source_rejects_newly_visible_non_one_corridor
                    # A spent trail can be 2 just after the land bonus, but not a larger visible stack.
                    or (nextTile.visible and not 1 <= nextTile.army <= maxVisibleTrailArmy and not (allowContradictedTrail and nextTile.delta.gainedSight))
                    or (nextTile.visible and not nextTile.delta.gainedSight and not (wasDiscoveredEnemyTile and self.is_friendly_team(nextTile.player, tile.player)))
                    or turnsNegative > 7
                    or consecutiveUndiscovered > 20
                    or dist > 30
            )

        inputTiles = {}
        logbook.info(f"Looking for fog army path of value {delta} to tile {str(tile)}, prioritizeCityWallSource {prioritizeCityWallSource}")
        # we want the path to get army up to 0, so start it at the negative delta (positive)
        inputTiles[tile] = ((0, 0, 0, delta, 0, 0, 0, 0, False), 0)

        fogSourcePath = breadth_first_dynamic_max(
            self.map,
            inputTiles,
            valFunc,
            maxTurns=depthLimit,
            maxDepth=depthLimit,
            maxTime=1.0,
            noNeutralCities=not allowVisionlessObstaclesAndCities,
            noNeutralUndiscoveredObstacles=not allowVisionlessObstaclesAndCities,
            priorityFunc=prioFunc,
            skipFunc=fogSkipFunc,
            searchingPlayer=armyPlayer,
            logResultValues=True,
            noLog=False)
        if fogSourcePath is not None:
            logbook.info(
                f"        For new army at tile {str(tile)} we found fog source path???? {str(fogSourcePath)}")
        else:
            logbook.info(f"        NO fog source path for new army at {str(tile)} depth {depthLimit} for delta {delta}")
        return fogSourcePath

    def find_next_fog_city_candidate_near_tile(
            self,
            cityPlayer: int,
            tile: Tile,
            cutoffDist: int = 12,
            distanceWeightReduction: int = 3,
            wallBreakWeight: float = 2.0,
            emergenceWeight: float = 1.0,
            doNotConvert: bool = False,
            forceConnected: bool = False,
            wallExpansionCapacityByTile: typing.Dict[Tile, int] | None = None,
            requiredCandidateTiles: typing.Set[Tile] | None = None
    ) -> Tile | None:
        """
        Looks for a fog city candidate nearby a given tile, and convert it to player owned if so.

        @param cityPlayer:
        @param tile:
        @param cutoffDist:
        @param distanceWeightReduction: the larger this number, the less distance will scale the result (and the more emergenceVal / wall_break_val will scale it).
        @param wallBreakWeight: the larger this number, the more wallbreak value will matter.
        @param doNotConvert: if True, this method will not convert the city to player owned for you.
        @param wallExpansionCapacityByTile: optional contiguous unseen-land capacity for each
            potential fog city; when provided, this expansion capacity replaces the intergeneral
            wall-breach shortcut score as the wall-break evidence used for fog-land city placement.
        @param requiredCandidateTiles: optional exhaustive candidate filter used when wall-break
            inference has already narrowed the viable gate tiles.
        @return:
        """

        armyPlayerObj = self.map.players[cityPlayer]
        missingCities = armyPlayerObj.cityCount - 1 - len(armyPlayerObj.cities)
        if missingCities <= 0:
            return

        gen = self.map.players[self.map.player_index].general
        genSpan = self.map.get_distance_between(gen, tile)
        genMapRaw = self._boardAnalysis.intergeneral_analysis.aMap.raw

        alliedPlayers = self.map.get_teammates(cityPlayer)
        # Tests/test_FogLandBuilder.py test_should_prune_dead_fog_land_prediction_on_empty_discovery:
        # a tile the neutral flood disproved for this player can't be their fog city either.
        disprovedTiles = self._get_active_fog_disproved_tiles(cityPlayer)

        def valFunc(
                thisTile: Tile,
                prioObject
        ):
            dist, _, validLocation = prioObject
            if not validLocation:
                return None

            if forceConnected:
                anyConn = False
                for t in thisTile.movable:
                    if t.player in alliedPlayers:
                        anyConn = True
                    break
                if not anyConn:
                    return None

            if thisTile.visible or thisTile == tile or dist == 0:
                return None

            if thisTile in disprovedTiles:
                return None

            if requiredCandidateTiles is not None and thisTile not in requiredCandidateTiles:
                return None

            isPotentialFogCity = thisTile.isCity and thisTile.isNeutral
            isPotentialFogCity = isPotentialFogCity or thisTile.isUndiscoveredObstacle
            if not isPotentialFogCity:
                return None

            wallBreakBonus = self._boardAnalysis.enemy_wall_breach_scores.raw[thisTile.tile_index]
            if not wallBreakBonus or wallBreakBonus < 3:
                wallBreakBonus = 0
            else:
                wallBreakBonus = wallBreakBonus * wallBreakWeight

            expansionCapacityFactor = 1.0
            if wallExpansionCapacityByTile is not None:
                expansionCapacity = wallExpansionCapacityByTile.get(thisTile, 0)
                if expansionCapacity <= 0:
                    return None
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
                # the intergeneral wall-breach score measures shortcut distance for OUR attack path,
                # not whether the enemy's missing city can explain its scoreboard land. In particular
                # unreachable BFS distances (~1000) turn into enormous bogus bonuses for tiny sealed
                # pockets. Once the fog builder knows how much contiguous unseen land a city would
                # join/connect, use that capacity as the wall-break evidence instead: a 107-tile
                # enemy cannot plausibly have its missing cities embedded only in a 23-tile pocket,
                # but can certainly have them in the large bottom-left mass.
                wallBreakBonus = 0
                expansionCapacityFactor = expansionCapacity / max(1, armyPlayerObj.tileCount)

            emergenceVal = (1 + self.emergenceLocationMap[cityPlayer].raw[thisTile.tile_index] * emergenceWeight + wallBreakBonus) / (dist + distanceWeightReduction)
            val = emergenceVal * expansionCapacityFactor
            return val, True  # has to be tuple or logging blows up i guess

        def prioFunc(
                nextTile: Tile,
                prioObject
        ):
            (dist, _, validLocation) = prioObject

            dist += 1
            if nextTile.isUndiscoveredObstacle:
                # try to path around obstacles over going through them..? Takes 2 extra moves to
                # go around an obstacle to the other side so at minimum make it cost that
                # much extra so going around is otherwise equal to through
                dist += 2
                for t in nextTile.movable:
                    if t.isObstacle:
                        continue

                    if genMapRaw[nextTile.tile_index] + 4 < genMapRaw[t.tile_index] < 150:
                        dist -= 2

            if not validLocation:
                dist += 0.5

            if dist > 1:
                validLocation = True

            return dist, 0, validLocation

        def fogSkipFunc(
                nextTile: Tile,
                prioObject
        ):
            if prioObject is None:
                return True

            (dist, _, validLocation) = prioObject

            # logbook.info("nextTile {}: negArmy {}".format(nextTile.toString(), negArmy))
            return (
                    (nextTile.visible and not nextTile.delta.gainedSight)
                    or dist > cutoffDist
            )

        inputTiles = {}
        # we want the path to get army up to 0, so start it at the negative delta (positive)
        inputTiles[tile] = ((0, 0, True), 0)
        for player in self.map.players:
            for city in player.cities:
                if city.discovered:
                    continue
                inputTiles[city] = ((-2, 0, False), 0)

        fogSourcePath = breadth_first_dynamic_max(
            self.map,
            inputTiles,
            valFunc,
            maxTime=100000.0,
            noNeutralCities=False,
            noNeutralUndiscoveredObstacles=False,
            priorityFunc=prioFunc,
            skipFunc=fogSkipFunc,
            searchingPlayer=cityPlayer,
            logResultValues=True,
            noLog=True)
        if fogSourcePath is not None:
            newFogCity = fogSourcePath.tail.tile
            if not doNotConvert:
                self.convert_fog_city_to_player_owned(newFogCity, cityPlayer)
            logbook.info(
                f"        Found new fog city!???? {str(newFogCity)}")
            return newFogCity

        else:
            logbook.info(f"        NO alternate fog city found for {str(tile)} depth ")

        return None

    def remove_nearest_fog_city(self, cityPlayerIndex: int, tile: Tile, distanceIfNotExcessCities: int):
        """
        Looks for a fog city near this tile and remove it if found.
        If the player has too many cities on the map vs their actual city count, removes with unlimited distance.

        @param cityPlayerIndex:
        @param tile:
        @param distanceIfNotExcessCities: The cutoff removal distance to use if the map doesn't have too many player cities on it already.

        @return:
        """

        cityPlayer = self.map.players[cityPlayerIndex]
        extraCities = len(cityPlayer.cities) + 1 - cityPlayer.cityCount

        logbook.info(f'Looking for fog city near {str(tile)} for player {cityPlayerIndex} with extraCities {extraCities} from discovered city.')

        skipTiles = set()
        for t in self.map.get_all_tiles():
            if t.discoveredAsNeutral and t.delta.discovered:
                skipTiles.add(t)

        badCityPath = SearchUtils.breadth_first_find_queue(
            self.map,
            [tile],
            # t in self.fog_cities_by_player[cityPlayerIndex]
            goalFunc=lambda t, army, dist: t.isCity and not t.discovered and t.player == cityPlayerIndex,
            maxDepth=200,
            skipTiles=skipTiles,
            bypassDefaultSkipLogic=True,
            noLog=True)

        if badCityPath is not None:
            badCity = badCityPath.tail.tile
            logbook.info(f'Found removable fog city {str(badCity)} via path {str(badCityPath)}')
            if extraCities > 0 or badCityPath.length <= distanceIfNotExcessCities:
                logbook.info(f'  Fog city {str(badCity)} removed.')
                self.reset_temp_tile_marked(badCity)
                extraCities -= 1
            else:
                logbook.info(f'  Fog city {str(badCity)} NOT REMOVED due to not meeting length / excess city requirements.')
        else:
            logbook.info(f'  No fog city path found to remove.')

    def resolve_fog_emergence(
            self,
            player: int,
            sourceFogArmyPath: Path,
            fogTile: Tile,
    ) -> Army | None:
        existingArmy = None
        armiesFromFog = []
        existingArmy = self.armies.pop(fogTile, None)
        if existingArmy is not None and existingArmy.player == player:
            armiesFromFog.append(existingArmy)

        node = sourceFogArmyPath.start.next
        while node is not None:
            logbook.info(f"resolve_fog_emergence tile {str(node.tile)}")
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_route_fog_army_through_newly_visible_non_one
            # Keep the route hypothesis, but let the updated fog-city budget decide whether a hidden general was drained.
            if (self.opponent_tracker is not None and fogTile.visible and fogTile.delta.gainedSight
                    and node.tile.isGeneral and node.tile.player == player and not node.tile.visible):
                node = node.next
                continue
            fogArmy = self.armies.pop(node.tile, None)
            if fogArmy is not None and self.is_friendly_team(fogArmy.player, player):
                logbook.info(f"  ^ was army {str(node.tile)}")
                armiesFromFog.append(fogArmy)
            if not node.tile.visible:
                if not node.tile.discovered and node.tile.player != player:
                    node.tile.isTempFogPrediction = True
                    self.map.players[player].tiles.append(node.tile)
                # if node.tile.army > 0:
                node.tile.army = 1
                node.tile.player = player
                if self.map.is_army_bonus_turn:
                    node.tile.army += 1
                if self.map.is_city_bonus_turn and (node.tile.isCity or node.tile.isGeneral):
                    node.tile.army += 1
            node = node.next

        maxArmy = None
        candidateArmies = SearchUtils.where(armiesFromFog, lambda army: army.entangledValue is not None)
        if len(candidateArmies) == 0:
            candidateArmies = armiesFromFog
        for army in candidateArmies:
            if maxArmy is None or maxArmy.value < army.value:
                maxArmy = army

        if maxArmy is not None:
            # update path on army
            node = sourceFogArmyPath.get_reversed().start
            while node is not None and node.tile != maxArmy.tile:
                node = node.next

            if node is not None:
                node = node.next
                while node is not None:
                    maxArmy.update_tile(node.tile)
                    node = node.next

            # scrap other armies from the fog
            for army in armiesFromFog:
                if army != maxArmy:
                    logbook.info(f"  ^ scrapping {str(army)} as it was not largest on emergence path")
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_compound_shared_revert_entries_in_emergence_scraps
                    # - these are the WRONG hypotheses of a family whose maxArmy
                    # was just CONFIRMED real by the emergence. scrapEntangled=True
                    # tore down the whole family per sibling - including maxArmy
                    # itself - and force-restored the family's shared departure
                    # ledger once per sibling, resurrecting the confirmed-departed
                    # stack as a phantom family alongside the correctly tracked
                    # real one (K v159/160 minted next to the real v271 in the
                    # 6BogjdW-7 t1133 repro). Scrapping each wrong sibling
                    # individually keeps the family alive until the end, so the
                    # live-family departure guard protects entries shared with
                    # maxArmy while wrong-branch-private speculation still undoes.
                    self.scrap_army(army, scrapEntangled=False)

            self.resolve_entangled_armies(maxArmy)
            logbook.info(f'set fog source for {str(fogTile)} to {str(maxArmy)}')
            if maxArmy.scrapped:
                # sometimes we can inadvertently scrap this army during this process, but this is the one we definitely want to keep.
                maxArmy.scrapped = False
            maxArmy.update_tile(fogTile)
            maxArmy.update()
            maxArmy.last_moved_turn = self.map.turn - 1
            # maxArmy.player = fogTile.player
            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_duplicate_army_out_of_fog covers the case where resolve_fog_emergence returns an army but it's not added to self.armies[fogTile]. This causes find_new_armies to create a duplicate army. Uncommenting this line fixes the duplication.
            self.armies[fogTile] = maxArmy
            maxArmy.path = sourceFogArmyPath
            maxArmy.expectedPaths = []
        else:
            # then this is a brand new army because no armies were on the fogPath, but we set the source path to 1's still
            maxArmy = Army(fogTile)
            # armies told to load from fog ignore the tiles army. In this case, we want to explicitly respect it.
            if not fogTile.visible:
                maxArmy.value = fogTile.army - 1
            else:
                maxArmy.last_seen_turn = self.map.turn
                # Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_intercept_enemy_24_instead_of_routing_general_backwards
                # (live Nlre3Gi9F t71): a positive emergence on an already-visible tile is direct
                # observational proof the army ARRIVED this turn - armies do not spawn on non-city
                # tiles and increment income is accounted before the emergence pipeline, so the
                # appearance can only be movement. The pre-existing-army branch above already stamps
                # last_moved_turn for the same reason; without the stamp here the minted army kept the
                # constructor default 0, both stationary interception gates (the BotDefense bypass and
                # the interceptor's own prune) read the inbound visible 23-stack as parked since turn
                # 0, and interception never ran. gainedSight emergences stay unstamped: a tile that
                # just entered vision may be revealing a long-parked army rather than a mover.
                if not fogTile.delta.gainedSight:
                    maxArmy.last_moved_turn = self.map.turn - 1

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_initialize_expected_paths_when_army_emerges_from_fog
            # (live Nlre3Gi9F t71): the manual mint path must initialize the same decision state
            # as get_or_create_army_at. Without expected paths the confirmed visible 23-stack had
            # no econ/general threat hypotheses, so interception planning under-valued blocking it
            # and expansion treated the emergency as ordinary filler.
            maxArmy.expectedPaths = ArmyTracker.get_army_expected_path(
                self.map, maxArmy, self.general, self.player_targets, log_debug=self.log_debug)

            # self.armies[fogTile] = maxArmy
            maxArmy.path = sourceFogArmyPath

        return maxArmy

    def merge_armies(self, largerArmy: Army, smallerArmy: Army, finalTile: Tile, armyDict: typing.Dict[Tile, Army] | None = None):
        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'FOG DEBUG: Merging armies - larger: {str(largerArmy)} (value {largerArmy.value}), smaller: {str(smallerArmy)} (value {smallerArmy.value}) at {finalTile}')
        if self.log_debug:
            logbook.info(
                f'ARMY_MERGE_START turn={self.map.turn} larger={largerArmy} smaller={smallerArmy} finalTile={finalTile} '
                f'largerValue={largerArmy.value} smallerValue={smallerArmy.value} finalTileArmyBefore={finalTile.army} '
                f'largerEntangledValue={largerArmy.entangledValue} smallerEntangledValue={smallerArmy.entangledValue} '
                f'largerEntangled={[str(entangled) for entangled in largerArmy.entangledArmies]} '
                f'smallerEntangled={[str(entangled) for entangled in smallerArmy.entangledArmies]}')
        self.armies.pop(largerArmy.tile, None)
        self.armies.pop(smallerArmy.tile, None)
        largerArmy.absorb_fog_tile_reverts(smallerArmy)
        smallerArmy.fogTileReverts = {}
        # entanglement references must stay bidirectional and duplicate-free:
        # merging mutually-entangled clones would otherwise copy largerArmy
        # into its own list and duplicate every already-shared sibling.
        # NOTE: do not 'fix' the duplicate/self-reference multiplicity in these
        # copies without re-baselining the entanglement resolution math -
        # downstream iteration (resolve/scrap loops) currently processes
        # duplicate entries multiple times and the residual-minting behavior
        # in test_should_collide_entangled_and_de_entangle_multiple_armies_correctly
        # load-bears on it. Deduping here drops the post-merge fog army count
        # in 'only larger emerges' from 2 to 1.
        largerArmy.entangledArmies.extend(smallerArmy.entangledArmies)
        self.scrap_army(smallerArmy, scrapEntangled=False)
        for entangled in smallerArmy.entangledArmies:
            entangled.entangledArmies.append(largerArmy)
        if largerArmy.entangledValue is None:
            largerArmy.entangledValue = largerArmy.value
        if smallerArmy.entangledValue is None:
            smallerArmy.entangledValue = smallerArmy.value
        largerArmy.entangledValue += smallerArmy.entangledValue

        if largerArmy.tile != finalTile:
            largerArmy.update_tile(finalTile)

        if armyDict is None:
            armyDict = self.armies

        armyDict[finalTile] = largerArmy
        largerArmy.update()
        if self.log_debug:
            logbook.info(
                f'ARMY_MERGE_COMPLETE turn={self.map.turn} army={largerArmy} finalTile={finalTile} '
                f'valueAfter={largerArmy.value} entangledValueAfter={largerArmy.entangledValue} '
                f'finalTileArmyAfter={finalTile.army} entangled={[str(entangled) for entangled in largerArmy.entangledArmies]}')
        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'FOG DEBUG: Merge completed - final army: {str(largerArmy)} with value {largerArmy.value} at {finalTile}')

    def collide_armies(self, movingArmy: Army, targetArmy: Army, finalTile: Tile, armyDict: typing.Dict[Tile, Army] | None = None):
        if self.log_debug:
            logbook.info(
                f'ARMY_COLLIDE_START turn={self.map.turn} moving={movingArmy} target={targetArmy} finalTile={finalTile} '
                f'movingValue={movingArmy.value} targetValue={targetArmy.value} finalTileArmyBefore={finalTile.army} '
                f'movingPlayer={movingArmy.player} targetPlayer={targetArmy.player} finalTilePlayer={finalTile.player}')
        self.armies.pop(movingArmy.tile, None)
        self.armies.pop(targetArmy.tile, None)
        movingArmy.absorb_fog_tile_reverts(targetArmy)
        targetArmy.fogTileReverts = {}

        if not self.map.is_player_on_team_with(movingArmy.player, targetArmy.player):
            # determine expected army value
            if (targetArmy.value < movingArmy.value and not finalTile.visible) or (finalTile.player == movingArmy.player and finalTile.visible):
                targetArmy.value = 0
                self.scrap_army(targetArmy, scrapEntangled=True)
            else:
                targetArmy.value -= movingArmy.tile.delta.armyDelta
        elif finalTile.isGeneral and finalTile.player != movingArmy.player:
            self.scrap_army(movingArmy, scrapEntangled=True)
        else:
            self.scrap_army(targetArmy, scrapEntangled=True)

        if movingArmy.tile != finalTile:
            movingArmy.update_tile(finalTile)

        if armyDict is None:
            armyDict = self.armies

        armyDict[finalTile] = movingArmy
        movingArmy.update()
        if self.log_debug:
            logbook.info(
                f'ARMY_COLLIDE_COMPLETE turn={self.map.turn} moving={movingArmy} target={targetArmy} finalTile={finalTile} '
                f'movingValueAfter={movingArmy.value} targetValueAfter={targetArmy.value} finalTileArmyAfter={finalTile.army} '
                f'movingScrapped={movingArmy.scrapped} targetScrapped={targetArmy.scrapped}')

    def has_perfect_information_of_player_cities_and_general(self, player: int):
        mapPlayer = self.map.players[player]
        if mapPlayer.general is not None and mapPlayer.general.isGeneral and self.has_perfect_information_of_player_cities(player):
            # then we have perfect information about the player, no point in tracking emergence values
            return True

        return False

    def try_track_own_move(self, army: Army, skip: typing.Set[Tile], trackingArmies: typing.Dict[Tile, Army]):
        if self.map.last_player_index_submitted_move is not None:
            # then map determined it did something and wasn't dropped. Execute it.
            src, dest, move_half = self.map.last_player_index_submitted_move
            if src.visible:
                logbook.info(f'executing OUR move {str(self.map.last_player_index_submitted_move)}')

                self.army_moved(army, dest, trackingArmies)

    def try_track_army(
            self,
            army: Army,
            skip: typing.Set[Tile],
            trackingArmies: typing.Dict[Tile, Army]
    ):
        """
        Attempt to follow a previously-tracked army into adjacent tiles using tile deltas,
        falling back to fog-move guesses (fogBois) when no delta-consistent destination is
        found. Another team's general tile is never a valid fog-move destination since a
        real capture would eliminate the owner and be broadcast.

        @param army: the tracked army to move.
        @param skip: tiles already claimed by other armies this turn.
        @param trackingArmies: out-param accumulating armies confirmed moved this turn.
        """
        armyTile = army.tile
        if army.scrapped:
            self.armies.pop(armyTile, None)
            return

        if army.tile in skip:
            logbook.info(f"Army {str(army)} was in skip set. Skipping")
            return
        # army may have been removed (due to entangled resolution)
        if armyTile not in self.armies:
            logbook.info(f"Skipped armyTile {armyTile.toString()} because no longer in self.armies?")
            return
        # army = self.armies[armyTile]
        if army.tile != armyTile:
            raise Exception(
                f"bitch, army key {armyTile.toString()} didn't match army tile {str(army)}")

        # if army.tile.was_visible_last_turn() and army.tile.delta.unexplainedDelta == 0:
        #

        armyRealTileDelta = 0 - army.tile.delta.armyDelta
        # armyUnexplainedDelta = self.unaccounted_tile_diffs.get(adjacent, adjacent.delta.armyDelta)
        # if army.tile.visible and self.unaccounted_tile_diffs
        if armyRealTileDelta == 0 and army.tile.visible and not army.tile.delta.gainedSight:
            logbook.info(f'army didnt move...? {str(army)}')
            army.update()
            return

        # if armyRealTileDelta == 0 and armyTile.visible:
        #     # Army didn't move...?
        #     continue
        logbook.info(
            f"{str(army)} army.value {army.value} actual delta {army.tile.delta.armyDelta}, armyRealTileDelta {armyRealTileDelta}")
        foundLocation = False
        # if army.tile.delta.armyDelta == expectedDelta:
        #    # army did not move and we attacked it?

        if army.visible and army.player == army.tile.player and army.value < army.tile.army - 1:
            self.handle_gathered_to_army(army, skip, trackingArmies)
            return

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_small_gather_adj_to_fog_should_not_double_gather_from_fog -
        # a visible tile with no unexplained army LOSS cannot be a vacated move source: a real move-out drops the tile
        # to army 1 (a negative delta), and any simultaneous incoming stack large enough to net a positive delta makes
        # tile.army > army.value+1, which the gather check above handles instead. This army's +2 (10,13->10,14 merge)
        # was already honored by lastmove's map-detected move; without this gate the leftover source-side -2 at 10,13
        # made the fog-move speculation relocate the just-gathered stack onto a random fog neighbor (11,14), minting a
        # phantom duplicate of a stack that never left.
        unexplainedSourceDelta = self.unaccounted_tile_diffs.get(army.tile, army.tile.delta.armyDelta)
        if (unexplainedSourceDelta >= 0
                and army.tile.visible
                and not army.tile.delta.gainedSight
                and army.tile.player == army.player):
            logbook.info(f"{str(army)} tile gained or held army (unexplainedSourceDelta {unexplainedSourceDelta}), army stayed")
            army.update()
            return

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_recreate_annihilated_attacker_in_fog_on_move_collision
        # A visible enemy tile that lost armies but whose departure the map already
        # consumed (unexplainedDelta 0, no armyMovedHere, no toTile) did not move -
        # its stack died fighting (e.g. it attacked our moving stack and was
        # annihilated; live repro QUj_32tby t144: a43 hit our departing b60). Without
        # this gate the fog-move speculation below "relocated" the dead stack onto
        # the only adjacent fog tile and kept tracking a phantom.
        if (army.tile.visible
                and army.tile.delta.armyDelta < 0
                and army.tile.delta.unexplainedDelta == 0
                and not army.tile.delta.armyMovedHere
                and army.tile.delta.toTile is None):
            logbook.info(f"{str(army)} departure already attributed (died fighting), scrapping tracker")
            self.unaccounted_tile_diffs.pop(army.tile, None)
            self.scrap_army(army)
            return

        lostVision = (army.visible and not army.tile.visible)
        # lostVision breaking stuff?
        # army values are 1 less than the actual tile value, so +1
        if (
                1 == 1
                # and not lostVision
                and army.visible
                and army.tile.visible
                and army.tile.delta.armyDelta == 0
                and army.tile.player == army.player
        ):
            # army hasn't moved
            army.update()
            if not army.scrapped and not army.visible:
                army.value = army.tile.army - 1
            self.check_for_should_scrap_unmoved_army(army)
            return

        # army probably moved. Check adjacents for the army
        for adjacent in army.tile.movable:
            if adjacent.isMountain:
                continue

            foundLocation = self.test_army_adjacent_move(army, adjacent, skip, trackingArmies)

            if foundLocation:
                break

        if not foundLocation:
            if not army.visible and not army.tile.visible:
                # let the fog mover handle it
                return
            # now try fog movements?
            fogBois = []
            fogCount = 0
            for adjacent in army.tile.movable:
                if adjacent.isMountain or adjacent.isNotPathable:
                    continue

                # fogged armies cant move to other fogged tiles when army is uncovered unless that player already owns the other fogged tile
                legalFogMove = (army.visible or adjacent.player == army.player)
                # UnitTests/test_fix_armytracker_crashes.py::ArmyTrackerCrashFixTests::test_try_track_army_does_not_offer_enemy_general_as_fog_destination
                # Another team's general can never be an ambiguous fog-move destination: if the army
                # had actually captured it, the owner would be eliminated, which is broadcast game
                # state we would already know about. Offering known enemy generals as fogBois sent
                # entangled splits onto them and crashed in move_army_into_fog on the Tile.player
                # ownership guard (live ffa UZaLRtz-e t226: 'trying to set general tile 11,10 player
                # from 6 to 5').
                fogTargetIsEnemyGeneral = adjacent.isGeneral and not self.map.is_player_on_team_with(adjacent.player, army.player)
                if not adjacent.was_visible_last_turn() and self.army_could_capture(army, adjacent) and legalFogMove and not fogTargetIsEnemyGeneral:
                    # if (closestFog == None or self.distMap[adjacent.x][adjacent.y] < self.distMap[closestFog.x][closestFog.y]):
                    #    closestFog = adjacent
                    expected = army.value
                    expectCaptured = False
                    if self.map.is_player_on_team_with(adjacent.delta.oldOwner, army.player):
                        expected += adjacent.delta.oldArmy
                        expectCaptured = True
                    else:
                        expected -= adjacent.delta.oldArmy
                        if expected < 0:
                            expectCaptured = True

                    if adjacent.visible and ((not expected * 0.7 < adjacent.army < expected * 1.3) or (expectCaptured and adjacent.player != army.player)):
                        continue

                    fogBois.append(adjacent)
                    fogCount += 1

                expectedAdjDelta = 0
                adjDelta = self.unaccounted_tile_diffs.get(adjacent, adjacent.delta.armyDelta)
                # expectedAdjDelta = 0
                logbook.info(
                    f"  adjacent delta raw {adjacent.delta.armyDelta} expectedAdjDelta {expectedAdjDelta}")
                logbook.info(
                    f"  armyDeltas: army {str(army)} {armyRealTileDelta} - adj {adjacent.toString()} {adjDelta} expAdj {expectedAdjDelta}")
                # expectedDelta is fine because if we took the expected tile we would get the same delta as army remaining on army tile.
                if ((armyRealTileDelta > 0 or
                     (not army.tile.visible and
                      adjacent.visible and
                      adjacent.delta.armyDelta != expectedAdjDelta)) and
                        adjDelta - armyRealTileDelta == army.tile.delta.expectedDelta):
                    foundLocation = True
                    logbook.info(
                        f"    Army (Based on expected delta?) probably moved from {str(army)} to {adjacent.toString()}")
                    self.unaccounted_tile_diffs.pop(army.tile, None)
                    self.army_moved(army, adjacent, trackingArmies)
                    break

            if not foundLocation and len(fogBois) > 0 and army.player != self.map.player_index and (
                    army.tile.was_visible_last_turn()):  # prevent entangling and moving fogged cities and stuff that we stopped incrementing
                fogArmies = []
                originTile = army.tile
                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_dup_stack_across_adjacent_fog_tiles
                # covers a just-fogged enemy stack speculatively moved to the only fog
                # neighbor while its origin tile kept the last-seen army belief;
                # find_new_armies then minted an INDEPENDENT tracker on the vacated
                # tile and the bot counted one real stack as two. While the origin
                # stays under fog, "the army stayed" is unfalsifiable, so it must be
                # encoded as an entangled alternative ON the origin tile - not left
                # as a bare tile belief for a duplicate mint.
                originStayPossible = (
                    not originTile.visible
                    and originTile.player == army.player
                    and originTile.army > 1
                    and not originTile.isGeneral)
                if len(fogBois) == 1 and not originStayPossible:
                    fogTarget = fogBois[0]
                    # if fogTarget.visible and not fogTarget.army > 5:
                    #     self.scrap_army(army)
                    #     return
                    foundLocation = True
                    logbook.info(f"    WHOO! Army {str(army)} moved into fog at {fogBois[0].toString()}!?")
                    self.move_army_into_fog(army, fogTarget)
                    # UnitTests/test_fix_armytracker_crashes.py::ArmyTrackerCrashFixTests::test_try_track_army_does_not_offer_enemy_general_as_fog_destination
                    # General tiles keep their recorded owner (predicted teammate generals could still
                    # land here as legalFogMove targets even though enemy generals are excluded from
                    # fogBois above); flipping them would trip the Tile.player general-ownership guard.
                    if fogCount == 1 and not fogTarget.isGeneral:
                        logbook.info("closestFog and fogCount was 1, converting fogTile to be owned by player")
                        fogTarget.player = army.player
                    self.unaccounted_tile_diffs.pop(army.tile, None)
                    self.army_moved(army, fogTarget, trackingArmies, dontUpdateOldFogArmyTile=True)

                else:
                    # validFogDests = []
                    # for fogBoi in fogBois:
                    #
                    foundLocation = True
                    logbook.info(f"    Army {str(army)} IS BEING ENTANGLED! WHOO! EXCITING!")
                    fogDests = fogBois
                    if originStayPossible:
                        fogDests = [originTile] + fogBois
                    entangledArmies = army.get_split_for_fog(fogDests)
                    stayClone: Army | None = None
                    if originStayPossible:
                        stayClone = entangledArmies[0]
                    # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
                    # these branches are mutually exclusive locations for ONE stack. Keep every branch as an
                    # internal entangled hypothesis, but let only one write enemy ownership into playerMap;
                    # otherwise each alternative fabricates another land tile and the fog builder deletes
                    # unrelated edge fill to compensate. Prefer the destination already implied by the
                    # army's expected path, falling back to deterministic adjacency order.
                    canonicalFogTarget = fogBois[0]
                    for expectedPath in army.expectedPaths:
                        if (expectedPath is not None and expectedPath.start is not None and expectedPath.start.next is not None
                                and expectedPath.start.tile == army.tile and expectedPath.start.next.tile in fogBois):
                            canonicalFogTarget = expectedPath.start.next.tile
                            break
                    for i, fogBoi in enumerate(fogDests):
                        logbook.info(
                            f"    Army {str(army)} entangled moved to {str(fogBoi)}")
                        if fogBoi == originTile:
                            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_dup_stack_across_adjacent_fog_tiles
                            # stay hypothesis: keep the entangled clone keyed on the
                            # origin tile; its existing fog belief already shows the
                            # army there. The clone is keyed AFTER the move loop
                            # because move_army_into_fog pops armies[army.tile] and
                            # every clone still reports the origin tile at that
                            # point - keying it here would get it popped by the next
                            # clone's move call.
                            self.unaccounted_tile_diffs.pop(originTile, None)
                            continue
                        self.move_army_into_fog(entangledArmies[i], fogBoi, claimTile=fogBoi == canonicalFogTarget)
                        self.unaccounted_tile_diffs.pop(entangledArmies[i].tile, None)
                        self.army_moved(entangledArmies[i], fogBoi, trackingArmies, dontUpdateOldFogArmyTile=True)
                    if stayClone is not None:
                        self.armies[originTile] = stayClone
                return

            if army.player != army.tile.player and army.tile.was_visible_last_turn():
                logbook.info(f"  Army {str(army)} got eated? Scrapped for not being the right player anymore")
                self.scrap_army(army, scrapEntangled=True)

        army.update()

    def get_or_create_army_at(
            self,
            tile: Tile,
            skip_expected_path: bool = False
    ) -> Army:
        try:
            army = self.armies[tile]
        except KeyError:
            army = None
        if army is not None:
            return army

        logbook.info(f'creating new army at {str(tile)} in get_or_create.')
        army = Army(tile)
        army.last_moved_turn = 0
        if army.tile.delta.fromTile is not None or army.tile.delta.unexplainedDelta != 0:
            army.last_moved_turn = self.map.turn - 1
        if not tile.visible:
            army.last_moved_turn = self.map.turn - 2  # this should only really happen on incrementing fog cities or on initial unit test map load
            army.value = tile.army - 1
        else:
            army.last_seen_turn = self.map.turn

        if not skip_expected_path:
            if self.log_debug:
                nearbyTrackedArmies = []
                for trackedArmy in self.armies.values():
                    nearbyTrackedArmies.append(
                        f'{trackedArmy}:tile={trackedArmy.tile}:value={trackedArmy.value}:tileArmy={trackedArmy.tile.army}:scrapped={trackedArmy.scrapped}')
                logbook.info(
                    f'EXPECTED_PATH_DEBUG_CALL context=get_or_create turn={self.map.turn} army={army} '
                    f'tile={army.tile} value={army.value} tileArmy={army.tile.army} visible={army.tile.visible} '
                    f'discovered={army.tile.discovered} skip_expected_path={skip_expected_path} '
                    f'nearbyTrackedArmies={" | ".join(nearbyTrackedArmies)}')
            army.expectedPaths = ArmyTracker.get_army_expected_path(self.map, army, self.general, self.player_targets, log_debug=self.log_debug)
            logbook.info(f'set army {str(army)} expected path to {str(army.expectedPaths)}')

        self.armies[tile] = army
        if self.log_debug:
            logbook.info(
                f'ARMY_CREATE turn={self.map.turn} army={army} tile={tile} visible={tile.visible} discovered={tile.discovered} '
                f'player={tile.player} tileArmy={tile.army} delta={tile.delta.armyDelta} unexplainedDelta={tile.delta.unexplainedDelta} '
                f'fromTile={tile.delta.fromTile} toTile={tile.delta.toTile} skip_expected_path={skip_expected_path} '
                f'expectedPaths={[str(path) for path in army.expectedPaths]}')

        return army

    def handle_gathered_to_army(self, army: Army, skip: typing.Set[Tile], trackingArmies: typing.Dict[Tile, Army]):
        logbook.info(
            f"Army {str(army)} tile was just gathered to (or city increment or whatever), nbd, update it.")
        unaccountedForDelta = abs(army.tile.delta.armyDelta)
        source = self.find_visible_source(army.tile)
        if source is None:
            logbook.info(
                f"Army {str(army)} must have been gathered to from under the fog, searching:")
            self.handle_unaccounted_delta(army.tile, army.player, unaccountedForDelta)
        else:
            if source in self.armies:
                sourceArmy = self.armies[source]
                larger = sourceArmy
                smaller = army
                if sourceArmy.value < army.value:
                    larger = army
                    smaller = sourceArmy
                logbook.info(
                    f"Army {str(army)} was gathered to visibly from source ARMY {sourceArmy.toString()} and will be merged as {larger.toString()}")
                skip.add(larger.tile)
                skip.add(smaller.tile)
                self.merge_armies(larger, smaller, army.tile)
                return
            else:
                logbook.info(f"Army {str(army)} was gathered to visibly from source tile {source.toString()}")
                trackingArmies[army.tile] = army
        army.update()

    def test_army_adjacent_move(
            self,
            army: Army,
            adjacent: Tile,
            skip: typing.Set[Tile],
            trackingArmies: typing.Dict[Tile, Army]
    ) -> bool:
        unexplainedSourceDelta = self.unaccounted_tile_diffs.get(army.tile, army.tile.delta.armyDelta)
        armyRealTileDelta = 0 - unexplainedSourceDelta
        unexplainedAdjDelta = self.unaccounted_tile_diffs.get(adjacent, 0)
        positiveUnexplainedAdjDelta = 0 - unexplainedAdjDelta
        adjacentIncludesArmy = SearchUtils.any_where(army.entangledArmies, lambda a: a.tile == adjacent)
        if adjacentIncludesArmy:
            logbook.info(f"    Army skipping {str(army)} -> {adjacent} because there was already an entangled army at this tile.")
            return False

        if adjacent.delta.gainedSight and adjacent.army < positiveUnexplainedAdjDelta // 2:
            logbook.info(f"    Army skipping {str(army)} -> {adjacent} because gained sight and doesn't have much army.")
            return False

        # only works when the source army is still visible
        if armyRealTileDelta > 0 and abs(unexplainedAdjDelta) - abs(armyRealTileDelta) == 0:
            logbook.info(
                f"    Army probably moved from {str(army)} to {adjacent.toString()} based on unexplainedAdjDelta {unexplainedAdjDelta} vs armyRealTileDelta {armyRealTileDelta}")
            self.unaccounted_tile_diffs.pop(army.tile, None)
            self.unaccounted_tile_diffs.pop(adjacent, None)
            self.army_moved(army, adjacent, trackingArmies)
            return True
        elif not army.tile.visible and positiveUnexplainedAdjDelta > 1:
            if positiveUnexplainedAdjDelta * 1.1 - army.value > 0 and army.value > positiveUnexplainedAdjDelta // 2 - 1:
                logbook.info(
                    f"    Army probably moved from {str(army)} to {adjacent.toString()} based on unexplainedAdjDelta {unexplainedAdjDelta} vs armyRealTileDelta {armyRealTileDelta}")
                self.unaccounted_tile_diffs[army.tile] = unexplainedSourceDelta - unexplainedAdjDelta
                self.unaccounted_tile_diffs.pop(adjacent, None)
                self.army_moved(army, adjacent, trackingArmies)
                return True
        elif adjacent.delta.gainedSight and armyRealTileDelta > 0 and positiveUnexplainedAdjDelta * 0.9 < armyRealTileDelta < positiveUnexplainedAdjDelta * 1.25:
            logbook.info(
                f"    Army (WishyWashyFog) probably moved from {str(army)} to {adjacent.toString()}")
            self.unaccounted_tile_diffs.pop(army.tile, None)
            self.unaccounted_tile_diffs.pop(adjacent, None)
            self.army_moved(army, adjacent, trackingArmies)
            return True
        elif positiveUnexplainedAdjDelta != 0 and abs(positiveUnexplainedAdjDelta) - army.value == 0:
            # handle fog moves?
            logbook.info(
                f"    Army (SOURCE FOGGED?) probably moved from {str(army)} to {adjacent.toString()}. adj (dest) visible? {adjacent.visible}")
            oldTile = army.tile
            if oldTile.army > army.value - positiveUnexplainedAdjDelta and not oldTile.visible:
                newArmy = adjacent.army
                logbook.info(
                    f"Updating tile {oldTile.toString()} army from {oldTile.army} to {newArmy}")
                # NEVER modify visible tile army values
                if not oldTile.visible:
                    oldTile.army = army.value - positiveUnexplainedAdjDelta + 1

            self.unaccounted_tile_diffs.pop(adjacent, None)
            self.army_moved(army, adjacent, trackingArmies)
            return True

        return False

    def _get_fog_source_coverage(self, armyTile: Tile, sourceFogArmyPath: Path, excludeDestination: bool = False) -> int:
        """
        Side-effect-free estimate of how much army a fog-source path can explain for an emergence.
        When excludeDestination is set, the emerged tile's own tracker is not counted.
        """
        emergenceValueCovered = sourceFogArmyPath.value - armyTile.army
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_over_emerge_fog_island_dips:
        # when an already-tracked army lies anywhere on the resolved fog-source path, its value is
        # direct evidence for the amount that can leave the fog. The best-first path value only sums
        # the speculative tile beliefs it happened to traverse and can badly undercount that known
        # stack after a fog-land rebuild redistributes filler values, causing a phantom secondary
        # emergence even though resolve_fog_emergence immediately consumes the correct tracker.
        pathTiles = sourceFogArmyPath.tileList[1:] if excludeDestination else sourceFogArmyPath.tileList
        for pathTile in pathTiles:
            existingSourceArmy = self.armies.get(pathTile)
            if existingSourceArmy is None or not self.is_friendly_team(existingSourceArmy.player, armyTile.player):
                continue
            existingSourceValue = existingSourceArmy.value
            if existingSourceArmy.entangledValue is not None:
                existingSourceValue = max(existingSourceValue, existingSourceArmy.entangledValue)
            emergenceValueCovered = max(emergenceValueCovered, existingSourceValue)
        return emergenceValueCovered

    def use_fog_source_path_and_increase_emergence(
            self,
            armyTile: Tile,
            sourceFogArmyPath: Path,
            delta: int,
            emergingPlayer: int = -1,
            depthLimit: int | None = None,
    ) -> bool:
        """
        Verifies whether a fog source path was good or not and returns True if good, False otherwise.
        Handles notifying army emergence for poor army resolution paths.

        @param armyTile:
        @param sourceFogArmyPath:
        @param delta: the (positive) tile delta to be matching against for the fog path.
        @return:
        """
        player = sourceFogArmyPath.start.tile.player
        if player == -1:
            try:
                a = self.armies[sourceFogArmyPath.start.tile]
            except KeyError:
                a = None
            if a is not None:
                player = a.player

        convertedCity = False
        dist = 0
        for tile in sourceFogArmyPath.tileList:
            isVisionLessNeutCity = tile.isCity and tile.isNeutral and not tile.visible
            if tile.isUndiscoveredObstacle or isVisionLessNeutCity:
                self.convert_fog_city_to_player_owned(tile, player)
                convertedCity = True

            if convertedCity:
                increase = 1 + sourceFogArmyPath.length - dist
                self.emergenceLocationMap[player][tile] += increase

            dist += 1

        fogPath = sourceFogArmyPath.get_reversed()
        emergenceValueCovered = self._get_fog_source_coverage(armyTile, sourceFogArmyPath)
        self.fogPaths.append(fogPath)
        minRatio = 0.85
        leeway = min(4, self.map.turn // 50) + 1

        isGoodResolution = emergenceValueCovered + leeway > delta * minRatio  # +3 offsets incorrect fog guess tiles moved over by the army at lower emergence values
        logbook.info(
            f"emergenceValueCovered ({emergenceValueCovered} + leeway {leeway}) > delta {delta} * {minRatio} ({armyTile.army * minRatio:.1f}) : {isGoodResolution}")
        if not isGoodResolution:
            armyEmergenceValue = max(4.0, delta - emergenceValueCovered)
            logbook.info(
                f"  WAS POOR RESOLUTION! Adding emergence for player {armyTile.player} armyTile {armyTile.toString()} value {armyEmergenceValue}")
            self.new_army_emerged(armyTile, armyEmergenceValue, emergingPlayer=emergingPlayer, distance=depthLimit)
        else:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_connect_large_emergence_back_into_fog_land:
            # even when existing fog armies fully explain the emerged value, the visible emergence
            # tile itself is still hard connectivity evidence and must anchor the next fog rebuild.
            # The speculative source path is only one possible route out of the fog, so deliberately
            # do NOT mark those path tiles permanent here; the normal connected-set fill can choose
            # and revise the actual connection route as more information arrives.
            self.unrecaptured_emergence_events[player].add(armyTile)

        return isGoodResolution

    def check_for_should_scrap_unmoved_army(self, army: Army):
        thresh = self.track_threshold - 1
        if self.map.get_distance_between(self.general, army.tile) < 5:
            thresh = 4
        if self.map.get_distance_between(self.general, army.tile) < 2:
            thresh = 2

        if (
                (army.tile.visible and army.value < thresh)
                or (not army.tile.visible and army.value < thresh)
        ):
            logbook.info(f"  Army {str(army)} Stopped moving. Scrapped for being low value")
            self.scrap_army(army, scrapEntangled=False)

    def scrap_unmoved_low_armies(self):
        for army in list(self.armies.values()):
            if army.last_moved_turn < self.map.turn - 1:
                self.check_for_should_scrap_unmoved_army(army)

    @classmethod
    def get_army_expected_path(
            cls,
            map: MapBase,
            army: Army,
            general: Tile,
            playerTargets: typing.List[Tile],
            negativeTiles: typing.Set[Tile] | None = None,
            log_debug: bool = False
    ) -> typing.List[Path]:
        """
        Returns none if asked to predict a friendly army path.

        Returns the path to the nearest player target out of the tiles,
         WHETHER OR NOT the army can actually reach that target or capture it successfully.

        @param army:
        @return:
        """
        if isinstance(army, Tile):
            raise AssertionError('Dont call this with tiles instead of army')

        if log_debug:
            logbook.info(
                f'EXPECTED_PATH_DEBUG_ENTRY turn={map.turn} army={army} tile={army.tile} '
                f'value={army.value} tileArmy={army.tile.army} player={army.player} '
                f'visible={army.tile.visible} discovered={army.tile.discovered} '
                f'negativeCount={0 if negativeTiles is None else len(negativeTiles)} '
                f'targets={[str(target) for target in playerTargets]}')

        if map.is_tile_friendly(army.tile):
            # Why would we be using this for friendly armies...?
            if log_debug:
                logbook.info(f'EXPECTED_PATH_DEBUG_RETURN_FRIENDLY turn={map.turn} army={army} tile={army.tile}')
            return []

        if army.value <= 0:
            if army.tile.army > 1:
                army.value = army.tile.army - 1
            else:
                if log_debug:
                    logbook.info(
                        f'EXPECTED_PATH_DEBUG_RETURN_NO_ARMY turn={map.turn} army={army} tile={army.tile} '
                        f'value={army.value} tileArmy={army.tile.army}')
                return []

        remainingCycleTurns = 50 - map.turn % 50

        if negativeTiles is None:
            negativeTiles = set()

        def log_expected_path_source(source: str, path: Path | None):
            if not log_debug:
                return
            visibleTiles = []
            if path is not None:
                for pathTile in path.tileList:
                    if pathTile.visible:
                        visibleTiles.append(str(pathTile))
            logbook.info(
                f'EXPECTED_PATH_DEBUG_SOURCE turn={map.turn} source={source} army={army} '
                f'path={path} visibleTiles={visibleTiles}')

        pathA = ArmyTracker.get_army_expected_path_non_flank(map, army, general, playerTargets, negativeTiles=negativeTiles)
        log_expected_path_source('non_flank_a', pathA)
        if log_debug:
            logbook.info(f'EXPECTED_PATH_DEBUG_NON_FLANK_RESULT turn={map.turn} army={army} path={pathA}')
        if pathA and pathA.length > 0:
            negativeTiles.update(pathA.tileList)
            if log_debug:
                logbook.info(
                    f'EXPECTED_PATH_DEBUG_NEGATIVE_AFTER_NON_FLANK turn={map.turn} army={army} '
                    f'negativeTiles={[str(tile) for tile in negativeTiles]}')
        pathB = ArmyTracker.get_army_expected_path_flank(map, army, general, negativeTiles=negativeTiles, log_debug=log_debug)
        log_expected_path_source('flank_b', pathB)
        if log_debug:
            logbook.info(f'EXPECTED_PATH_DEBUG_FLANK_RESULT turn={map.turn} army={army} path={pathB}')

        matrices = []

        paths = []
        if pathA is not None and pathA.length > 0:
            paths.append(pathA)
            matrices.append(map.distance_mapper.get_tile_dist_matrix(pathA.tail.tile))
        if pathB is not None and pathB.length > 0 and not SearchUtils.any_where(paths, lambda p: p.tail.tile == pathB.tail.tile):
            paths.append(pathB)
            if pathB.length > 2:
                pathC = ArmyTracker.get_army_expected_path_flank(map, army, general, skipTiles=pathB.tileList[3:], negativeTiles=negativeTiles, log_debug=log_debug)
                log_expected_path_source('flank_c', pathC)
                if log_debug:
                    logbook.info(f'EXPECTED_PATH_DEBUG_FLANK_C_RESULT turn={map.turn} army={army} path={pathC}')
                if pathC is not None and pathC.length > 0 and pathC.tail.tile != pathB.tail.tile:
                    paths.append(pathC)
                    matrices.append(map.distance_mapper.get_tile_dist_matrix(pathC.tail.tile))
            matrices.append(map.distance_mapper.get_tile_dist_matrix(pathB.tail.tile))

        if len(matrices) == 0:
            matrices.append(map.distance_mapper.get_tile_dist_matrix(general))
        summed = MapMatrix.get_summed(matrices)
        # summed.negate()
        pathD = ArmyTracker.get_expected_enemy_expansion_path(map, army.tile, general, negativeTiles=set(itertools.chain.from_iterable(p.tileList for p in paths)), maxTurns=max(15, remainingCycleTurns), prioMatrix=summed)
        log_expected_path_source('expansion_d', pathD)
        if log_debug:
            logbook.info(f'EXPECTED_PATH_DEBUG_EXPANSION_D_RESULT turn={map.turn} army={army} path={pathD}')
        if pathD is not None and pathD.length > 0:
            paths.append(pathD)
            # MapMatrix.subtract_from_matrix(summed, map.distance_mapper.get_tile_dist_matrix(pathD.tail.tile))
            MapMatrix.add_to_matrix(summed, map.distance_mapper.get_tile_dist_matrix(pathD.tail.tile))
            pathE = ArmyTracker.get_expected_enemy_expansion_path(map, army.tile, general, negativeTiles=set(itertools.chain.from_iterable(p.tileList for p in paths)), maxTurns=max(15, remainingCycleTurns), prioMatrix=summed)
            log_expected_path_source('expansion_e', pathE)
            if log_debug:
                logbook.info(f'EXPECTED_PATH_DEBUG_EXPANSION_E_RESULT turn={map.turn} army={army} path={pathE}')
            if pathE is not None and pathE.length > 0:
                paths.append(pathE)

        if len(paths) > 1:
            secondTile = paths[0].tileList[1]
            noAltExits = True
            for otherPath in paths[1:]:
                if otherPath.tileList[1] != secondTile:
                    noAltExits = False
                    break
            if noAltExits:
                skips = {secondTile}

                pathF = ArmyTracker.get_expected_enemy_expansion_path(map, army.tile, general, negativeTiles=set(itertools.chain.from_iterable(p.tileList for p in paths)), prioMatrix=summed, maxTurns=remainingCycleTurns, skipTiles=skips)
                log_expected_path_source('expansion_f', pathF)
                if log_debug:
                    logbook.info(f'EXPECTED_PATH_DEBUG_EXPANSION_F_RESULT turn={map.turn} army={army} path={pathF}')
                if pathF is not None and pathF.length > 0:
                    paths.append(pathF)
        if log_debug:
            logbook.info(
                f'EXPECTED_PATH_DEBUG_RETURN turn={map.turn} army={army} '
                f'paths={[str(path) for path in paths]}')
        for path in paths:
            logbook.info(f"Army {army} NEW expected path: {path}")
        return paths

    @classmethod
    def get_army_expected_path_non_flank(
            cls,
            map: MapBase,
            army: Army,
            general: Tile,
            player_targets: typing.List[Tile],
            negativeTiles: typing.Set[Tile] | None = None
    ) -> Path | None:
        """
        Returns none if asked to predict a friendly army path.

        Returns the path to the nearest player target out of the tiles,
         WHETHER OR NOT the army can actually reach that target or capture it successfully.

        @param army:
        @return:
        """

        if army.value <= 0:
            return None

        if army.tile.isCity and len(army.expectedPaths) == 0 and army.tile.lastMovedTurn < map.turn - 2:
            return None

        if army.player == map.player_index or army.player in map.teammates:
            return None

        armyDistFromGen = map.get_distance_between(general, army.tile)

        skip = set()
        skipCutoff = 3 * army.value // 4

        for player in map.players:
            if not map.is_player_on_team_with(player.index, map.player_index):
                continue

            for tile in player.tiles:
                if tile.army > skipCutoff and not tile.isCity and not tile.isGeneral and map.is_tile_visible_to(tile, army.player):
                    skip.add(tile)

        def goalFunc(tile: Tile, armyAmt: int, dist: int) -> bool:
            # don't pick cities over general as tiles when they're basically the same distance from gen, pick gen if its within 2 tiles of other tiles.
            if dist + 2 < armyDistFromGen and tile in player_targets:
                return True
            if tile == map.generals[map.player_index]:
                return True
            return False

        if len(army.entangledArmies) > 0:
            for entangled in army.entangledArmies:
                skip.add(entangled.tile)
                for entangledPath in entangled.expectedPaths:
                    skip.update(entangledPath.tileList)

        logbook.info(f'Looking for army {str(army)}s expected non-flank movement path:')
        path = SearchUtils.breadth_first_find_queue(
            map,
            [army.tile],
            # goalFunc=lambda tile, armyAmt, dist: armyAmt + tile.army > 0 and tile in player_targets,  # + tile.army so that we find paths that reach tiles regardless of killing them.
            goalFunc=goalFunc,
            prioFunc=lambda t: (not t.visible, t.player == army.player, t.army if t.player == army.player else 0 - t.army),
            skipTiles=skip,
            maxTime=1.0,
            maxDepth=23,
            noNeutralCities=army.tile.army < 150,
            searchingPlayer=army.player,
            negativeTiles=negativeTiles,
            noLog=True)

        if path is None:
            return None
            # path = SearchUtils.breadth_first_find_queue(
            #     map,
            #     [army.tile],
            #     # goalFunc=lambda tile, armyAmt, dist: armyAmt + tile.army > 0 and tile in player_targets,  # + tile.army so that we find paths that reach tiles regardless of killing them.
            #     goalFunc=goalFunc,
            #     prioFunc=lambda t: (not t.visible, t.player == army.player, t.army if t.player == army.player else 0 - t.army),
            #     skipTiles=skip,
            #     maxTime=0.1,
            #     maxDepth=23,
            #     noNeutralCities=army.tile.army < 150,
            #     searchingPlayer=army.player,
            #     noLog=True)

        return path.get_positive_subsegment(forPlayer=army.player, teams=MapBase.get_teams_array(map), negativeTiles=negativeTiles)

    @classmethod
    def get_army_expected_path_flank(
            cls,
            map: MapBase,
            army: Army,
            general: Tile,
            skipTiles: typing.List[Tile] | None = None,
            negativeTiles: typing.Set[Tile] | None = None,
            log_debug: bool = False
    ) -> Path | None:
        """
        Returns none if asked to predict a friendly army path.

        Returns the path to the nearest player target out of the tiles,
         WHETHER OR NOT the army can actually reach that target or capture it successfully.

        @param army:
        @return:
        """

        if army.value <= 0:
            return None

        if army.tile.isCity and len(army.expectedPaths) == 0 and army.tile.lastMovedTurn < map.turn - 2:
            return None

        if army.player == map.player_index or army.player in map.teammates:
            return None

        debugFlankPathing = log_debug and False  # remove and false to turn this back on if debugging
        if debugFlankPathing:
            logbook.info(
                f'FLANK_PATH_DEBUG_START turn={map.turn} army={army} tile={army.tile} '
                f'value={army.value} tileArmy={army.tile.army} player={army.player} '
                f'visible={army.tile.visible} discovered={army.tile.discovered} '
                f'negativeCount={0 if negativeTiles is None else len(negativeTiles)} '
                f'skipTilesCount={0 if skipTiles is None else len(skipTiles)}')

        def valueFunc(tile: Tile, prioVals) -> typing.Tuple | None:
            if tile.visible:
                if debugFlankPathing:
                    logbook.info(
                        f'FLANK_PATH_DEBUG_VALUE_REJECT_VISIBLE turn={map.turn} '
                        f'tile={tile} prioVals={prioVals}')
                return None

            value = 0 - map.get_distance_between(general, tile), 0
            if debugFlankPathing:
                logbook.info(
                    f'FLANK_PATH_DEBUG_VALUE_ACCEPT turn={map.turn} tile={tile} '
                    f'generalDist={map.get_distance_between(general, tile)} value={value} prioVals={prioVals}')
            return value

        def prioFunc(tile: Tile, prioVals) -> typing.Tuple | None:
            if tile.visible:
                if debugFlankPathing:
                    logbook.info(
                        f'FLANK_PATH_DEBUG_PRIO_REJECT_VISIBLE turn={map.turn} '
                        f'tile={tile} prioVals={prioVals}')
                return None

            priority = map.get_distance_between(general, tile), 0
            if debugFlankPathing:
                logbook.info(
                    f'FLANK_PATH_DEBUG_PRIO_ACCEPT turn={map.turn} tile={tile} '
                    f'priority={priority} prioVals={prioVals}')
            return priority

        skip = MapMatrixSet(map)

        visibleSkipCount = 0
        for tile in map.get_all_tiles():
            if tile.visible:
                skip.add(tile)
                visibleSkipCount += 1

        if skipTiles is not None:
            skip.update(skipTiles)
        if debugFlankPathing:
            candidateTiles = []
            for tile in map.get_all_tiles():
                candidateTiles.append(
                    f'{tile}:vis{tile.visible}:disc{tile.discovered}:p{tile.player}:a{tile.army}:skip{tile in skip}')
            logbook.info(
                f'FLANK_PATH_DEBUG_SKIP_SUMMARY turn={map.turn} visibleSkipCount={visibleSkipCount} '
                f'totalSkipCount={sum(1 for skipped in skip.raw if skipped)} candidates={" | ".join(candidateTiles)}')

        if len(army.entangledArmies) > 0:
            for entangled in army.entangledArmies:
                skip.add(entangled.tile)
                for entangledPath in entangled.expectedPaths:
                    skip.update(entangledPath.tileList)

        startTiles = {army.tile: ((0, 0), 0)}

        logbook.info(f'Looking for army {str(army)}s expected flank path:')
        path = SearchUtils.breadth_first_dynamic_max(
            map,
            startTiles,
            # goalFunc=lambda tile, armyAmt, dist: armyAmt + tile.army > 0 and tile in player_targets,  # + tile.army so that we find paths that reach tiles regardless of killing them.
            valueFunc=valueFunc,
            priorityFunc=prioFunc,
            skipTiles=skip,
            maxTime=1.0,
            maxDepth=30,
            noNeutralCities=army.tile.army < 150,
            searchingPlayer=army.player,
            noLog=True)

        if path is None:
            if debugFlankPathing:
                logbook.info(f'FLANK_PATH_DEBUG_RAW_RESULT_NONE turn={map.turn} army={army}')
            return None

        if debugFlankPathing:
            logbook.info(f'FLANK_PATH_DEBUG_RAW_RESULT turn={map.turn} path={path}')

        positivePath = path.get_positive_subsegment(forPlayer=army.player, teams=MapBase.get_teams_array(map), negativeTiles=negativeTiles)
        if debugFlankPathing:
            logbook.info(f'FLANK_PATH_DEBUG_POSITIVE_RESULT turn={map.turn} path={positivePath}')
        return positivePath

    def convert_fog_city_to_player_owned(self, tile: Tile, player: int, isTempFogPrediction: bool = True):
        if player == -1:
            raise AssertionError(f'lol player -1 in convert_fog_city_to_player_owned for tile {str(tile)}')
        wasUndisc = not tile.discovered
        tile.update(self.map, player, army=1, isCity=True, isGeneral=False)
        tile.update(self.map, TILE_OBSTACLE, army=0, isCity=False, isGeneral=False)
        tile.delta = TileDelta()
        if wasUndisc:
            tile.discovered = False
            tile.discoveredAsNeutral = False
            tile.isTempFogPrediction = isTempFogPrediction

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
        # repeated rebuilds can reselect the same fog-city hypothesis. Player.cities is a uniqueness
        # invariant used as the denominator for missing-city inference; duplicate entries would make
        # the quota depend on how many times a tile happened to be reconverted.
        if tile not in self.map.players[player].cities:
            self.map.players[player].cities.append(tile)
        self.map.update_reachable()

    def _retry_contradicted_fog_source(
            self, player: int, tile: Tile, delta: int, depthLimit: int | None, firstPath: Path,
    ) -> Path | None:
        """Retry an impossible trail without reusing its presumed source armies."""
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_route_fog_army_through_newly_visible_non_one
        maxVisibleTrailArmy = 2 if self.map.cycleTurn <= 5 else 1
        pathTiles = firstPath.tileList[1:]
        contradicted = next((t for t in pathTiles if t.visible and not 1 <= t.army <= maxVisibleTrailArmy), None)
        if contradicted is None:
            return firstPath

        blockedSources = {t for t in pathTiles if not t.visible and t.player == player
                          and (t.army > 1 or t.isCity or t.isGeneral)}
        armies = [a for t in pathTiles if (a := self.armies.get(t)) is not None
                  and self.is_friendly_team(a.player, player)]
        seenArmies: set[Army] = set()
        while armies:
            army = armies.pop()
            if army in seenArmies:
                continue
            seenArmies.add(army)
            blockedSources.add(army.tile)
            armies.extend(army.entangledArmies)
        viewInfo = self.opponent_tracker.view_info if self.opponent_tracker is not None else None
        if viewInfo is not None:
            sourceLabel = 'city/gen source' if any(t.isCity or t.isGeneral for t in blockedSources) else 'source'
            viewInfo.add_info_line(f'Fog {sourceLabel} veto: {contradicted} has {contradicted.army}')
        alternate = self.find_fog_source(player, tile, delta, depthLimit=depthLimit, excludedSourceTiles=blockedSources)
        if alternate is not None and (
                self._get_fog_source_coverage(tile, alternate, excludeDestination=True)
                + min(4, self.map.turn // 50) + 1 > delta * 0.85):
            return alternate

        self._rejected_fog_source_generals.update(t for t in blockedSources if t.isGeneral and t.player == player)
        self._place_unresolved_fog_source(player, tile, delta, pathTiles[0], contradicted)
        return None

    def _place_unresolved_fog_source(
            self, player: int, emerged: Tile, delta: int, firstStep: Tile, contradicted: Tile,
    ) -> None:
        """Anchor an unresolved reveal on the nearby side still in fog."""
        self.unrecaptured_emergence_events[player].add(emerged)
        # UnitTests/test_ArmyTrackerEmergence.py::ArmyTrackerEmergenceDepthTests.test_fog_source_only_infers_hidden_city_when_mobile_pool_is_short
        neighbors = [t for t in emerged.movable if not t.visible and (not t.isNotPathable or t.isUndiscoveredObstacle)]
        if not neighbors:
            return
        anchor = min(neighbors, key=lambda t: (
            t != firstStep, t.player != player,
            (t.x - emerged.x) * (contradicted.x - emerged.x) + (t.y - emerged.y) * (contradicted.y - emerged.y),
            t.tile_index))
        dx, dy = anchor.x - emerged.x, anchor.y - emerged.y
        stats = self.opponent_tracker.get_current_cycle_stats_by_player(player) if self.opponent_tracker is not None else None
        if (stats is not None and delta > max(0, stats.approximate_fog_army_available_total)
                and self.get_team_missing_city_count_by_player(player) > 0
                and self._boardAnalysis is not None and self._boardAnalysis.intergeneral_analysis is not None):
            candidates = {t for t in self.map.get_all_tiles() if not t.visible
                          and (t.isUndiscoveredObstacle or (t.isCity and t.isNeutral))
                          and (t.x - emerged.x) * dx + (t.y - emerged.y) * dy > 0
                          and abs(t.x - anchor.x) + abs(t.y - anchor.y) <= 4}
            city = self.find_next_fog_city_candidate_near_tile(player, emerged, cutoffDist=7, requiredCandidateTiles=candidates) if candidates else None
            if city is not None:
                if self.opponent_tracker.view_info is not None:
                    self.opponent_tracker.view_info.add_info_line(f'Fog source fallback: hidden city at {city}')
                return
        self._unresolved_fog_land_directions[emerged] = anchor
        self.should_recalc_fog_land_by_player[player] = True

    def handle_unaccounted_delta(self, tile: Tile, player: int, unaccountedForDelta: int) -> Army | None:
        """
        Sources a (positive) delta army amount from fog and announces army emergence if not well-resolved.
        Returns an army the army resolved to be, if one is found.
        DOES NOT create an army if a source fog army is not found.
        """

        # # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog covers a small visible +1 enemy tile delta adjacent to fog armies that were just pushed back into fog. Do not resolve that low-value visible tile growth through fog source pathing, or it creates a phantom tracked army at the visible tile.
        # if (tile.delta.discovered or tile.visible) and not tile.army > self.track_threshold and not unaccountedForDelta > self.track_threshold and len(self.map.players[player].tiles) > 4:
        #     return None

        depthLimit = self.get_emergence_max_depth_to_general_or_none(player, tile, unaccountedForDelta, useOpponentKnownFogTileArmy=False)
        generalDepthLimit = self.get_emergence_max_depth_to_general_or_none(player, tile, unaccountedForDelta)

        if tile not in self.skip_emergence_tile_pathings:
            sourceFogArmyPath = self.find_fog_source(
                player, tile, unaccountedForDelta, depthLimit=depthLimit,
                allowContradictedTrail=tile.visible and tile.delta.gainedSight)
            if sourceFogArmyPath is not None and tile.visible and tile.delta.gainedSight:
                sourceFogArmyPath = self._retry_contradicted_fog_source(
                    player, tile, unaccountedForDelta, depthLimit, sourceFogArmyPath)
            if sourceFogArmyPath is not None:
                limitFromTile = tile
                if tile.delta.toTile is not None and tile.delta.toTile.visible and not tile.visible:
                    limitFromTile = tile.delta.toTile
                self.unaccounted_tile_diffs.pop(tile, 0)
                # we can only depth-limit when we found SOME fog army path...
                # idk why this was originally filtering with toTile is None? But was failing test_should_know_the_general_is_literally_right_there__wtf
                if generalDepthLimit is not None and generalDepthLimit < 60 and (limitFromTile.delta.toTile is None or limitFromTile.delta.toTile.visible):
                    maxDistToGen = generalDepthLimit
                    logbook.info(f'WHOO LIMITING GENERAL BY {generalDepthLimit} from {limitFromTile} (tile was {tile}) BASED ON SHEER STANDING ARMY EMERGENCE')

                    self._limit_general_position_to_within_tile_and_distance(player, limitFromTile, maxDistToGen, alsoIncreaseEmergence=True, skipIfLongerThanExisting=True, emergenceAmount=unaccountedForDelta)

                if sourceFogArmyPath.start.tile.player != player:
                    if sourceFogArmyPath.start.tile.isGeneral:
                        raise Exception(f'WTF trying to path from a different general...? {sourceFogArmyPath}')
                    sourceFogArmyPath.start.tile.player = player

                wasGoodPath = self.use_fog_source_path_and_increase_emergence(tile, sourceFogArmyPath, unaccountedForDelta, depthLimit=depthLimit)
                if wasGoodPath:
                    self.pathed_fog_emergence_tiles.add(tile)

                return self.resolve_fog_emergence(player, sourceFogArmyPath, tile)

        if self.opponent_tracker is not None and unaccountedForDelta > self.track_threshold:
            self.opponent_tracker.notify_unresolved_emerged_army(tile, player, unaccountedForDelta)

        return None

    def get_emergence_max_depth_to_general_or_none(self, player: int, tile: Tile, unaccountedForDelta: int = -1, useOpponentKnownFogTileArmy: bool = True) -> int | None:
        """
        Returns the maximum general-distance bound implied by a player's fog
        standing army for an emergence at `tile`, or None when the delta does
        not imply a bound.

        @param player: the emerging player's index.
        @param tile: the tile the emergence is measured from.
        @param unaccountedForDelta: the emergence amount to test against the
            fog standing-army pool. Pass -1 to resolve it from the tile's
            residual unexplainedDelta - the army not explained by known
            movement - rather than the raw armyDelta, so fully explained
            captures do not count as fresh emergence evidence. Explicit
            callers pass the real emergence amount directly.
        @param useOpponentKnownFogTileArmy: whether to first subtract
            opponent-tracker known non-general fog tile army from the pool.
        @return: the distance bound, or None.
        """
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_double_fog_capture_emergence
        # and UnitTests/test_ArmyTrackerEmergence.py: the default must read the
        # residual unexplainedDelta, not the raw armyDelta - a fully explained
        # capture (armyDelta -87, unexplainedDelta 0) is not fresh emergence
        # evidence and must not bound the general's position. Explicit positive
        # amounts still run the standing-army heuristics unchanged.
        # TODO if we take into account the worst case amount of army they guaranteed have left on their tiles from OpponentTracker
        #  eg in test test_because_of_opponent_tracker_registering_max_possible_emergence_pulling_ALL_army_off_of_general_should_limit_gen_spawn we limit to dist 10
        #  but really we know they have at minimum 2x 2s left in that test so we could actually limit to 6 since 2 army can't be on the general from that knowledge.
        if unaccountedForDelta == -1:
            unaccountedForDelta = abs(tile.delta.unexplainedDelta)
        if unaccountedForDelta <= 0:
            return None
        armyPlayerObj = self.map.players[player]
        depthLimit = None
        armyInFog = armyPlayerObj.standingArmy - armyPlayerObj.visibleStandingArmy
        if useOpponentKnownFogTileArmy:
            ogArmyInFog = armyInFog
            armyInFog = max(0, min(armyInFog, armyInFog - self._get_known_non_general_fog_tile_extra_army(player, assumeUnderestimation=True)))
            logbook.info(f'general limiter adjusted from armyInFog {ogArmyInFog} to {armyInFog} base don _get_known_non_general_fog_tile_extra_army')
        if unaccountedForDelta > 2 * armyInFog - 4:
            depthLimit = self._calculate_maximum_general_distance_for_raw_fog_standing_army(armyPlayerObj, armyInFog)

        return depthLimit

    def _get_known_non_general_fog_tile_extra_army(self, player: int, assumeUnderestimation: bool = False) -> int:
        if self.opponent_tracker is None:
            return 0

        fogTileCountDict = self.opponent_tracker.get_player_fog_tile_count_dict(player)
        extraArmy = 0
        maxTileSize = 0
        for tileArmy, tileCount in fogTileCountDict.items():
            if tileArmy <= 1:
                continue
            extraArmy += (tileArmy - 1) * tileCount
            maxTileSize = max(tileArmy, maxTileSize)

        offset = 0
        # assume we overestimate their gather efficiency by a few tiles.
        #  We need to do this because if we thought they had no leftover 2's on a previous round, and they actually were inefficient and DID leave some leftover 2's,
        #  then we assume their gather moves this round could only gather 2s when they could gather a few 3's, making us off by a few.
        #  This offset is just a shot in the dark but hopefully it is pretty accurate.
        if assumeUnderestimation:
            offset = maxTileSize + 1
        return extraArmy - offset

    def add_need_to_track_city(self, city: Tile):
        logbook.info(f'armytracker tracking updated city for next scan: {str(city)}')
        self.updated_city_tiles.add(city)

    def rescan_city_information(self):
        for city in self.updated_city_tiles:
            self.check_need_to_shift_fog_city(city)

            self.check_if_this_city_was_actual_fog_city_location(city)

        for player in self.map.players:
            for city in player.cities:
                if not city.discovered:
                    self.check_need_to_shift_fog_city(city)

        for player in self.map.players:
            self._remove_excess_fog_cities_for_player(player)

        self.updated_city_tiles = set()

    def _remove_excess_fog_cities_for_player(self, player: Player) -> None:
        """
        Un-converts speculative undiscovered city predictions whose existence would put the
        player over their scoreboard-derived city count. cityCount includes the player's
        general, so a living player can own at most cityCount - 1 non-general cities.

        @param player: The player whose speculative city conversions should be reconciled.
        """
        if player.dead or player.capturedBy is not None or player.cityCount <= 0:
            return

        while len(player.cities) + 1 > player.cityCount:
            hiddenFogCities: typing.List[Tile] = [city for city in player.cities if not city.discovered]
            if len(hiddenFogCities) == 0:
                return

            knownCityAnchors: typing.List[Tile] = [city for city in player.cities if city.discovered]
            anchor = knownCityAnchors[0] if len(knownCityAnchors) > 0 else hiddenFogCities[0]
            cityCountBefore = len(player.cities)
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_unconvert_excess_fog_city_when_visible_city_accounts_for_city_count:
            # the existing excess-city removal path only ran when a city ownership transition was
            # observed. A real enemy city can instead become visible while already correctly owned
            # in the fog model, producing no transition at all; the hidden prediction it disproves
            # then survives indefinitely. Re-check the count invariant every rescan and use that
            # same nearest-fog-city removal path, with distanceIfNotExcessCities=-1 so ONLY an
            # actual excess-city violation can remove anything here.
            self.remove_nearest_fog_city(player.index, anchor, -1)
            if len(player.cities) == cityCountBefore:
                return

    def check_need_to_shift_fog_city(self, city: Tile) -> Tile | None:
        if not city.discovered:
            noFriendlies = True
            for t in city.movableNoObstacles:
                if self.map.is_tile_on_team_with(t, city.player):
                    noFriendlies = False
                    break

            if noFriendlies:
                newCity = self._find_replacement_fog_city_internal(city, forceConnected=True)
                return newCity

        if city.delta.oldOwner == city.player:
            return None
        if city.delta.oldOwner == -1:
            return None
        if city.was_visible_last_turn():
            return None

        if len(self.map.players[city.delta.oldOwner].cities) >= self.map.players[city.delta.oldOwner].cityCount + 1:
            logbook.info(f'Not shifting player {city.delta.oldOwner} city {str(city)} because already enough cities on the board.')
            return None

        newCity = self._find_replacement_fog_city_internal(city, forceConnected=True)

        return newCity

    def _find_replacement_fog_city_internal(self, city: Tile, forceConnected: bool):
        prevArmy = city.delta.oldArmy

        cityOwner = city.delta.oldOwner
        if not city.visible:
            cityOwner = city.player

        cityPlayer = self.map.players[cityOwner]

        logbook.info(f"_find_replacement_fog_city_internal FINDING NEXT FOG CITY FOR PLAYER {cityOwner} for not-fog-city tile {str(city)}")
        newCity = self.find_next_fog_city_candidate_near_tile(cityOwner, city, forceConnected=forceConnected)
        if not city.discovered:
            self.map.reset_wrong_undiscovered_fog_guess(city)
        if not city.isCity or cityOwner != city.player:
            cityPlayer.cities = [c for c in cityPlayer.cities if c != city]

        if newCity:
            newCity.army = prevArmy
            newCity.isTempFogPrediction = True

        return newCity

    def check_if_this_city_was_actual_fog_city_location(self, city: Tile):
        if not city.visible:
            return None
        if not city.isCity and not city.isGeneral:
            return None
        if city.isNeutral:
            return None
        if city.delta.oldOwner == city.player:
            return None

        # we just detected that player has this city.
        self.remove_nearest_fog_city(city.player, tile=city, distanceIfNotExcessCities=10)

    def detect_army_likely_breached_wall(self, armyPlayer: int, tile: Tile, delta: int | None = None) -> bool:
        """
        Returns true if an army emerging on tile likely breached a wall to get there.

        @param armyPlayer:
        @param tile:
        @param delta:
        @return:
        """

        emgMap = self.emergenceLocationMap[armyPlayer]

        def reasonablePathDetector(sourceTile: Tile, armyAmt: int, dist: int) -> bool:
            if sourceTile.isObstacle:
                return False
            if emgMap.raw[sourceTile.tile_index] <= 0:
                return False
            if sourceTile.visible:
                return False
            if sourceTile == tile:
                return False

            return True

        reasonablePath = SearchUtils.breadth_first_find_queue(self.map, [tile], reasonablePathDetector, noNeutralCities=True, maxDepth=6, noLog=True)
        if reasonablePath is not None:
            logbook.info(f'army {str(tile)} by p{armyPlayer} found a reasonable path, so non-wall-breach. Path {str(reasonablePath)}.')
            return False

        logbook.info(f'army {str(tile)} by p{armyPlayer} likely breached wall as no reasonable path was found.')

        return True

    # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_drop_fog_armies_when_enemy_fog_pool_exhausted and
    # UnitTests/test_ArmyTrackerEmergence.py::ArmyTrackerFogPoolDepletionTests.test_large_emergence_with_depleted_pool_drops_all_fog_armies -
    # OpponentTracker's fog-pool accounting is the authoritative ceiling for unseen mobile enemy army; when a city capture
    # or large emergence spends that pool, stale entangled fog hypotheses must be scrapped instead of surviving quota cleanup
    # because their entanglement excludes them from the ordinary over-score reducer.
    def _drop_exhausted_fog_armies(self, player: Player) -> None:
        """Drop stale non-city fog army families when OpponentTracker proves the player's mobile fog pool is exhausted."""
        if self.opponent_tracker is None or player.dead or self.map.is_player_on_team_with(self.map.player_index, player.index):
            return

        fogStats = self.opponent_tracker.get_current_cycle_stats_by_player(player.index)
        if fogStats is None:
            return

        availableFog = fogStats.approximate_fog_army_available_total
        hadEmergence = player.index in self._fog_emergence_players_this_turn
        hadCityGain = player.cityGainedTurn == self.map.turn
        isDepletionEvent = hadEmergence or hadCityGain
        dropAllFogArmies = availableFog < 0 or (isDepletionEvent and availableFog <= 2)
        if not dropAllFogArmies and not isDepletionEvent:
            return

        candidateArmies = [
            army for army in list(self.armies.values())
            if not army.scrapped
            and army.player == player.index
            and not army.tile.visible
            and not army.tile.isGeneral
            and not army.tile.isCity
            and army.last_seen_turn < self.map.turn
        ]

        for army in candidateArmies:
            if army.scrapped:
                continue
            shouldDropFamily = dropAllFogArmies or (isDepletionEvent and army.value > max(0, availableFog) + 2)
            if not shouldDropFamily:
                continue

            familyTiles = {army.tile}
            familyTiles.update(entangled.tile for entangled in army.entangledArmies)
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_drop_fog_armies_when_enemy_fog_pool_exhausted -
            # ordinary movement cleanup can scrap and unlink one family branch before verification runs; the surviving
            # siblings still carry that branch in their fogTileReverts ledger, so include those historical family claims
            # when flattening a fully depleted fog pool.
            for familyArmy in itertools.chain((army,), army.entangledArmies):
                familyTiles.update(familyArmy.fogTileReverts.keys())
            logbook.info(
                f'dropping exhausted fog army family {army.name} for player {player.index}: '
                f'availableFog={availableFog} hadEmergence={hadEmergence} hadCityGain={hadCityGain} '
                f'armyValue={army.value} tiles={[str(t) for t in familyTiles]}')
            self.scrap_army(army, scrapEntangled=True)
            for tile in familyTiles:
                trackedArmy = self.armies.get(tile)
                if trackedArmy is not None and trackedArmy.scrapped:
                    self.armies.pop(tile, None)
                if (tile not in self.armies
                        and not tile.visible and not tile.isGeneral and not tile.isCity and tile.player == player.index):
                    tile.army = 1 + int(self.map.is_army_bonus_turn)

    def verify_player_tile_and_army_counts_valid(self):
        """
        Makes sure we dont have too many fog tiles or too much fog army for what is visible and known on the player map.

        @return:
        """

        logbook.info(f'PLAYER FOG TILE RE-EVALUATION')
        for player in self.map.players:
            self._drop_exhausted_fog_armies(player)
            actualTileCount = player.tileCount

            mapTileCount = len(player.tiles)

            visibleMapTileCount = 0

            for tile in player.tiles:
                if tile.visible:
                    visibleMapTileCount += 1

            emgMap = self.emergenceLocationMap[player.index]

            if actualTileCount < mapTileCount:
                logbook.info(f'reducing player {player.index} over-tiles')
                realDists = SearchUtils.build_distance_map_matrix(self.map, list(self.tiles_ever_owned_by_player[player.index]))

                # strip extra tiles
                tilesAsEncountered = SearchUtils.HeapQueue()
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
                # the connected set is hard emergence/general evidence, not discretionary filler.
                # When retention and conversion disagree with the scoreboard quota, quota cleanup may
                # strip old remnants or edge fill but must not sever the connector it just rebuilt.
                requiredConnectedTiles = self.connectedByPlayer[player.index]
                for tile in player.tiles:
                    if not tile.discovered and tile not in requiredConnectedTiles:
                        dist = realDists[tile]
                        emergenceBonus = max(0.0, emgMap.raw[tile.tile_index])
                        tilesAsEncountered.put((emergenceBonus / (dist + 1) - 3 * dist + tile.army, tile))

                while mapTileCount > actualTileCount and tilesAsEncountered.queue:
                    toRemove: Tile
                    score, toRemove = tilesAsEncountered.get()
                    if not toRemove.isCity and not toRemove.isGeneral:
                        logbook.info(f'dropped player {player.index} over-tile tile {str(toRemove)}')
                        self.reset_temp_tile_marked(toRemove, noLog=True)
                        mapTileCount -= 1
                        try:
                            army = self.armies[toRemove]
                        except KeyError:
                            army = None
                        if army:
                            self.scrap_army(army, scrapEntangled=False)

                player.tiles = [t for t in self.map.get_all_tiles() if t.player == player.index]

            actualScore = player.score
            mapScore = 0
            visibleMapScore = 0
            entangledTracker = set()
            for tile in player.tiles:
                if tile.visible:
                    visibleMapScore += tile.army

                try:
                    army = self.armies[tile]
                except KeyError:
                    army = None
                if army is not None and len(army.entangledArmies) > 0:
                    if army.name in entangledTracker:
                        continue
                    entangledTracker.add(army.name)
                mapScore += tile.army

            if actualScore < mapScore:
                logbook.info(f'reducing player {player.index} over-score, actual {actualScore} vs map {mapScore}')
                # strip extra tiles
                tilesAsEncountered = HeapQueue()
                for tile in player.tiles:
                    genCityDePriority = 0

                    if tile.isGeneral or tile.isCity:
                        genCityDePriority = 50

                    if tile in self.armies:
                        genCityDePriority += 10

                    try:
                        tileArmy = self.armies[tile]
                    except KeyError:
                        tileArmy = None
                    if not tile.visible and (tileArmy is None or len(tileArmy.entangledArmies) == 0):
                        dist = self.map.get_distance_between(self.general, tile)
                        emergenceBonus = max(0.0, self.emergenceLocationMap[player.index][tile])
                        tilesAsEncountered.put((emergenceBonus - tile.lastSeen + genCityDePriority - dist / 10, tile))

                while mapScore > actualScore and tilesAsEncountered.queue:
                    toReduce: Tile
                    score, toReduce = tilesAsEncountered.get()
                    reduceTo = 1
                    if self.map.turn % 50 < 15:
                        reduceTo = 2

                    reduceBy = toReduce.army - reduceTo
                    if mapScore - reduceBy < actualScore:
                        reduceBy = mapScore - actualScore

                    logbook.info(f'reducing player {player.index} over-score tile {str(toReduce)} by {reduceBy}')

                    toReduce.army = toReduce.army - reduceBy
                    mapScore -= reduceBy
                    self.decremented_fog_tiles_this_turn.add(toReduce)
                    try:
                        army = self.armies[toReduce]
                    except KeyError:
                        army = None
                    if army:
                        army.value = toReduce.army - 1
                        if army.value <= 0:
                            self.scrap_army(army, scrapEntangled=False)

    def get_tile_emergence_for_player(self, tile: Tile, player: int) -> float:
        if player == -1:
            return 0

        return self.emergenceLocationMap[player][tile]

    def drop_incorrect_player_fog_around(self, neutralTile: Tile, forPlayer: int):
        """
        Does NOT remove tiles from players tile lists

        @param neutralTile:
        @param forPlayer:
        @return:
        """
        logbook.info(f'drop_incorrect_player_fog_around for player {forPlayer} wrong tile {str(neutralTile)}')
        q = deque()

        # TODO this might be droppable to 2 now that I fixed the ever_owned_by_player update order..
        playerTileAdvantageDepth = 3

        isDroppingChainedBadFog = forPlayer != -1
        if isDroppingChainedBadFog:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_prune_dead_fog_land_prediction_on_empty_discovery:
            # the -1 (neutral-discovery) wave must flood FIRST, ahead of the ever-owned territory waves.
            # Previously it was appended last, so every ever-owned seed's BFS claimed `visited` across the
            # whole predicted region before the -1 wave could reach it - including the neutral tile itself,
            # which gets pulled into the visible-ring seed expansion (neg1 wave popped 0 tiles in testing).
            # Because only curPlayer == -1 entries trigger reset_temp_tile_marked + should_recalc_fog_land,
            # the function was a no-op and dead fog predictions survived until some unrelated later recalc.
            # This is only done for a proven-wrong prediction (isDroppingChainedBadFog): for a never-owned
            # neutral (forPlayer == -1) the -1 claim is weak voronoi evidence, and flooding first steals
            # `visited` claims from the player waves - enough to perturb rebuild topology
            # (test_should_not_over_emerge_fog_island_dips is already flaky from island-id randomization,
            # so the else branch below deliberately keeps the -1 seed starved/last as it always was).
            q.append((-1, neutralTile))
            allFogTilesNearby = self.tiles_ever_owned_by_player[forPlayer].copy()

            def foreachFunc(t: Tile):
                allFogTilesNearby.add(t)
                return t.visible and t not in self.tiles_ever_owned_by_player[forPlayer]

            SearchUtils.breadth_first_foreach(self.map, list(self.tiles_ever_owned_by_player[forPlayer]), playerTileAdvantageDepth, foreachFunc=foreachFunc, noLog=True)
            for tile in allFogTilesNearby:
                q.append((forPlayer, tile))
        else:
            for p, tileSet in enumerate(self.tiles_ever_owned_by_player):
                allFogTilesNearby = tileSet.copy()

                def foreachFunc(t: Tile):
                    allFogTilesNearby.add(t)
                    return t.visible and t not in tileSet

                SearchUtils.breadth_first_foreach(self.map, list(tileSet), playerTileAdvantageDepth, foreachFunc=foreachFunc, noLog=True)
                for tile in allFogTilesNearby:
                    q.append((p, tile))
            # -1 appended last in the never-owned-neutral case, matching the historical starved wave.
            q.append((-1, neutralTile))

        # forPlayer == -1 has no meaningful player_connected_tiles index (-1 aliases the LAST player's
        # set) but that aliasing is embedded historical behavior; 'fixing' it to a union protects extra
        # tiles from reset and shifts rebuild topology. Kept identical.
        forPlayerRequiredConnected = self.player_connected_tiles[forPlayer]

        visited = set()
        while q:
            curPlayer: int
            curTile: Tile
            curPlayer, curTile = q.popleft()

            if curTile in visited:
                continue

            if curTile.discoveredAsNeutral and not curTile.delta.gainedSight and not curPlayer == -1:
                continue

            visited.add(curTile)

            if not curTile.discovered or curTile.isTempFogPrediction:
                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_keep_split_fog_army_value_when_visible_half_moves_on:
                # a tile hosting a live tracked fog army is hard 'was really there' evidence that outranks
                # the voronoi land claim, same as the emergence/ever-owned exemptions below and the
                # `t not in self.armies` filter in update_fog_prediction. Wiping it zeroed the tile's army
                # display out from under the tracker while the army object kept its value, so the tile
                # decayed to 1/2 even though the entangled hypothesis sat on it unchanged.
                tileHasLiveTrackedArmy = curTile in self.armies
                if isDroppingChainedBadFog:
                    if curPlayer == -1 and curTile.player == forPlayer and curTile not in forPlayerRequiredConnected and not tileHasLiveTrackedArmy:
                        self.should_recalc_fog_land_by_player[curTile.player] = True
                        # Tests/test_FogLandBuilder.py test_should_prune_dead_fog_land_prediction_on_empty_discovery:
                        # disprove the tile for forPlayer BEFORE the reset clears its player mark so the
                        # fog-land fill can never convert it back into a temp prediction. Only tiles that
                        # were actually predicted for forPlayer are disproved (not the whole claimed
                        # voronoi region): blanketing the region shifts rebuilt fog topology enough to
                        # redirect fog-army emergence attribution
                        # (test_should_not_over_emerge_fog_island_dips). Emergence/ever-owned tiles are
                        # exempt - hard 'was really there' evidence outranks the voronoi claim
                        # (test_should_build_land_between_known_emergences).
                        if (curTile not in self.uneliminated_emergence_events[forPlayer]
                                and curTile not in self.unrecaptured_emergence_events[forPlayer]
                                and curTile not in self.tiles_ever_owned_by_player[forPlayer]):
                            self.fog_disproved_tiles_by_player[forPlayer].add(curTile)
                        self.reset_temp_tile_marked(curTile)
                else:
                    if curTile.player != -1 and curPlayer != curTile.player and curTile not in forPlayerRequiredConnected and curTile.player != -1 and not tileHasLiveTrackedArmy:
                        self.should_recalc_fog_land_by_player[curTile.player] = True
                        self.reset_temp_tile_marked(curTile)

            if curTile.visible and curTile.discoveredAsNeutral and not curTile.delta.gainedSight and curTile != neutralTile:
                if isDroppingChainedBadFog:
                    if curTile not in self.tiles_ever_owned_by_player[forPlayer] and curTile.player != forPlayer:
                        continue
                # elif curPlayer != -1 and curTile not in self.tiles_ever_owned_by_player[curPlayer] and curTile.player != curPlayer:
                #     continue

            if not curTile.isUndiscoveredObstacle:
                for tile in curTile.movable:
                    # if tile not in visited:
                    q.append((curPlayer, tile))

    def _pre_army_track_handle_flipped_tiles(self):
        """To be called every time a tile is flipped from one owner to another owner by the map updates themselves."""

        # Runs before the traded-pair flip filter below and after every map-update
        # event handler, so dead/capturedBy state is final for witnessed-transfer
        # marking (UnitTests/test_FfaGeneralPlacement.py).
        self._finalize_general_land_evidence_transfers()

        recalcVis = set()
        for tile in self._flipped_tiles:
            recalcVis.add(tile)
            for v in tile.adjacents:
                recalcVis.add(v)

            if tile.player == -1:
                continue  #  and (tile.delta.oldOwner == -1 or not self.map.players[tile.delta.oldOwner].dead)  # not sure why this logic was here...?
            
            self.tiles_ever_owned_by_player[tile.player].add(tile)
            if self.opponent_tracker is not None:
                self.opponent_tracker.notify_tile_flipped_for_player(tile)

        for tile in recalcVis:
            for p in self.map.players:
                self.visible_tiles_by_player[p.index].raw[tile.tile_index] = False
            if tile.player >= 0:
                self.visible_tiles_by_player[tile.player].raw[tile.tile_index] = True
            for v in tile.visibleTo:
                if v.player >= 0:
                    self.visible_tiles_by_player[v.player].raw[tile.tile_index] = True
                    # we do now-visible by guessing, but seen requires verification
                    if v.visible:
                        self.seen_tiles_by_player[v.player].raw[tile.tile_index] = True
        
        self._handle_flipped_discovered_as_neutrals()

        if self.map.has_misty_veil and self.map.has_watchtower:
            for oldOwner, tile in self._flipped_by_army_tracker_this_turn:
                if self.map.is_tile_friendly(tile):
                    for mv in tile.movable:
                        if not mv.visible:
                            for playerMat in self.valid_general_positions_by_player:
                                playerMat.raw[mv.tile_index] = False

    def _post_army_track_handle_flipped_tiles(self):
        """To be called every time a tile is flipped from one owner to another owner by the map updates themselves."""

        reTilePlayers = set()
        for oldOwner, tile in self._flipped_by_army_tracker_this_turn:

            if oldOwner >= 0:
                reTilePlayers.add(oldOwner)
                if not self.map.is_player_on_team_with(oldOwner, tile.player):
                    self.unrecaptured_emergence_events[oldOwner].discard(tile)
            if tile.player >= 0:
                reTilePlayers.add(tile.player)

        if len(reTilePlayers) > 0:
            with self.perf_timer.begin_move_event(f're-tiling players {reTilePlayers}'):
                for playerIndex in reTilePlayers:
                    player = self.map.players[playerIndex]
                    player.tiles = []
                for tile in self.map.reachable_tiles:
                    if tile.player == -1 or tile.player not in reTilePlayers:
                        continue

                    player = self.map.players[tile.player]
                    player.tiles.append(tile)

        recheckPlayers = set()
        reFogLandPlayers = set()

        for tile in self._flipped_tiles:
            if tile.player != tile.delta.oldOwner and tile.delta.gainedSight:
                if tile.player != -1:
                    self.players_with_incorrect_tile_predictions.add(tile.player)
                if tile.delta.oldOwner != -1:
                    self.players_with_incorrect_tile_predictions.add(tile.delta.oldOwner)
            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_not_transfer_gather_queue_when_we_capture_enemy
            # our own mass capture flips dozens of our tiles at once; general-
            # candidate rechecks only make sense for enemy players, and
            # _check_over_elimination asserts on self/team by design.
            if tile.delta.discovered and tile.player != -1 and not self.map.is_tile_friendly(tile):
                recheckPlayers.add(tile.player)
                for adj in tile.movable:
                    if adj.player >= 0 and not self.map.is_tile_friendly(adj):
                        reFogLandPlayers.add(adj.player)
                if not self.map.is_tile_friendly(tile) and SearchUtils.any_where(tile.movable, lambda t: not t.visible):
                    self.discovered_enemy_land_connector_tiles[tile.player].add(tile)
                    reFogLandPlayers.add(tile.player)

                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_drag_informed_general_prediction_to_enemy_emergence:
                # this spread may only touch the DISCOVERED tile's owner matrix.
                # Running it for every player smeared pink's own emergence field
                # into the fog beside green's reveal (19+20/2=29 at (22,15)) and
                # dragged pink's joint FFA predicted general onto green's land.
                discoveredOwner = self.map.players[tile.player]
                emergence = self.emergenceLocationMap[discoveredOwner.index].raw[tile.tile_index]
                for movable in tile.movable:
                    if movable.discovered:
                        continue
                    movableEmergence = self.emergenceLocationMap[discoveredOwner.index].raw[movable.tile_index]
                    if emergence > movableEmergence:
                        self.emergenceLocationMap[discoveredOwner.index].raw[movable.tile_index] = movableEmergence + emergence // 2

            elif tile.player >= 0 and SearchUtils.any_where(tile.movable, lambda t: not t.discovered):
                reFogLandPlayers.add(tile.player)

            if self.map.is_tile_friendly(tile):
                continue

            if tile.delta.discovered:
                for player in self.map.players:
                    self.valid_general_positions_by_player[player.index].raw[tile.tile_index] = False

                if tile.isGeneral or (tile.isCity and tile.delta.discoveredExGeneralCity):
                    generalPositionPlayer = tile.player
                    if not tile.isGeneral:
                        generalPositionPlayer = -1
                        # Tests: UnitTests/test_FfaGeneralPlacement.py - a city proven
                        # to be an ex-general location is a permanent spawn-distance
                        # exclusion anchor for joint FFA placement even after resume.
                        if FfaGeneralPlacement.is_original_ffa(self.map):
                            self.ffa_general_placement.ex_general_blockers.add(tile)

                    for player in self.map.players:
                        if player.dead:
                            continue
                        if self.map.is_player_on_team_with(player.index, generalPositionPlayer):
                            if generalPositionPlayer != player.index and self.map.is_2v2:
                                def limitSpawnAroundAllyGen(t: Tile, dist: int) -> bool:
                                    if t.isObstacle or t.isCity:
                                        return True
                                    if dist > MAX_ALLY_SPAWN_DISTANCE or dist < MIN_ALLY_SPAWN_DISTANCE:
                                        self.valid_general_positions_by_player[player.index].discard(t)
                                    return False
                                # TODO stop bypassing default skip once server patch goes live with 2v2 ally distance limit check!
                                logbook.info(f'Limiting limitSpawnAroundAllyGen OUTSIDE dist {MAX_ALLY_SPAWN_DISTANCE} from {tile}')
                                SearchUtils.breadth_first_foreach_dist(self.map, [tile], 1000, foreachFunc=limitSpawnAroundAllyGen, bypassDefaultSkip=True)
                            continue

                        def limitSpawnAroundOtherGen(t: Tile):
                            self.valid_general_positions_by_player[player.index].discard(t)

                        logbook.info(f'Limiting limitSpawnAroundOtherGen at dist {self.min_spawn_distance} from {tile}')
                        SearchUtils.breadth_first_foreach(self.map, [tile], self.min_spawn_distance, foreachFunc=limitSpawnAroundOtherGen, bypassDefaultSkip=True)

                    if generalPositionPlayer != -1:
                        for t in self.map.get_all_tiles():
                            self.valid_general_positions_by_player[generalPositionPlayer].raw[t.tile_index] = False
                        self.valid_general_positions_by_player[generalPositionPlayer].raw[tile.tile_index] = True

        mustReLimit = False
        for tile in self._flipped_tiles:
            if tile.player == -1 and tile.delta.discovered:
                mustReLimit = True
                break

        # TODO why do we do this before we add new limitations below...?
        if mustReLimit:
            self.re_limit_gen_locations()

        for tile in self._flipped_tiles:
            for p in self.map.players:
                if p.general is not None:
                    continue
                if not tile.isGeneral or tile.player != p.index:
                    self.valid_general_positions_by_player[p.index].discard(tile)

            if self.map.is_tile_friendly(tile):
                continue

            if tile.player == -1:
                continue

            if tile.delta.gainedSight and tile.delta.oldOwner == tile.player:
                # We just walked up and now see this tile; the enemy already held it before.
                # This is NOT a fog-emergence event and tells us nothing new about their general location.
                if SearchUtils.any_where(tile.movable, lambda t: not t.visible):
                    self.discovered_enemy_land_connector_tiles[tile.player].add(tile)
                    reFogLandPlayers.add(tile.player)
                continue

            skip = False
            for mv in tile.movable:
                # if (mv.player == tile.player or mv.delta.oldOwner == tile.player) and not mv.delta.gainedSight and mv.discovered: # todo removed gainedsight?
                if (mv.player == tile.player or mv.delta.oldOwner == tile.player) and not mv.delta.gainedSight and mv.discovered:
                    skip = True

            if skip:
                continue

            if tile in self.pathed_fog_emergence_tiles:
                # then we knew about this army, skip it.
                continue

            # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
            # an enemy-vs-enemy capture flips every victim tile to the killer in
            # one turn; those are ownership transfers, not emergences, and each
            # one would otherwise fire a full-map emergence limit for the killer.
            if tile.delta.oldOwner >= 0:
                oldOwnerObj = self.map.players[tile.delta.oldOwner]
                if oldOwnerObj.capturedBy is not None or oldOwnerObj.dead:
                    continue

            p = self.map.players[tile.player]

            if (p.tileCount > 75 or p.cityCount > 1) and not self.map.is_custom_map:
                # self.re_limit_gen_locations()
                continue

            logbook.info(f'_flipped_tiles running limit_gen_position_from_emergence p{p}, tile {tile}')
            self.limit_gen_position_from_emergence(p, tile)

        for player in reFogLandPlayers:
            p = self.map.players[player]
            # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
            # a just-captured or friendly player has no hidden general to bound;
            # dead p2's stale tile count let this path force-pin a phantom
            # general on 15,3 during our capture reveal.
            if p.dead or p.capturedBy is not None or p.index == self.map.player_index or p.index in self.map.teammates:
                continue
            totalTiles = p.tileCount
            limitDist = totalTiles
            for t in self.tiles_ever_owned_by_player[p.index]:
                if t.player != p.index:
                    totalTiles += 1
                    limitDist += 1
                if t.visible:
                    limitDist -= 1

            # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
            # the general must sit on an unseen own tile, so it can never be
            # farther than their unseen-tile count (limitDist) from their visible
            # land. For big players this bound is only informative when most of
            # their land was just revealed (eg a capture reveal), so only pay
            # the BFS when it is tight enough to cut real candidates.
            bigPlayer = p.tileCount >= 25
            visibleElims = [t for t in self.tiles_ever_owned_by_player[p.index] if t.visible]
            if bigPlayer and (limitDist <= 0 or limitDist > 15 or len(visibleElims) == 0):
                continue
            with self.perf_timer.begin_move_event('extended tile dist limit by tile count'):
                # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
                # for the extended big-player bound, also block traversal through
                # tiles currently confirmed owned by other players; the general
                # cannot have crossed them, so reachability must go through
                # fog / own land only.
                self._limit_general_position_to_within_tiles_and_distance(
                    p.index,
                    visibleElims,
                    limitDist,
                    alsoIncreaseEmergence=False,
                    blockDiscoveredEnemyTiles=bigPlayer)

        for player in recheckPlayers:
            self._check_over_elimination(player)

    def limit_gen_position_from_emergence(self, p: Player, tile: Tile, emergenceAmount: int = -1):
        # ok then this tile is a candidate for limiting distance from general...?
        pLaunchTiming = self.player_launch_timings[tile.player]

        maxDist = self.map.turn - pLaunchTiming
        maxDist = min(maxDist, p.tileCount - 1)
        # if not tile.delta.gainedSight:
        #     maxDist = min(maxDist, p.tileCount)
        if self.map.turn <= 100 and (pLaunchTiming > 17 or (pLaunchTiming > 13 and self.map.turn < pLaunchTiming * 3)):
            # then, unless they did some real dumb stuff, they can't be further than than their launch timing dist, either
            # THIS produces bad behavior
            cycle1Trail1DistLimitAkaStartArmy = pLaunchTiming // 2  # no +1 because we're including the general as 0. So really a general launching with 9 army can only reach 8 tiles away from the general.
            trail1EndTurn = pLaunchTiming + cycle1Trail1DistLimitAkaStartArmy - 1

            if self.map.turn > trail1EndTurn + 1:
                expectedSecondLaunchArmy = (pLaunchTiming + cycle1Trail1DistLimitAkaStartArmy) // 2 + 1 - cycle1Trail1DistLimitAkaStartArmy
                tilesCapturedInAddlLaunches = p.tileCount - cycle1Trail1DistLimitAkaStartArmy
                turnToRetraverseAndGetFurther = trail1EndTurn + cycle1Trail1DistLimitAkaStartArmy

                if tilesCapturedInAddlLaunches < expectedSecondLaunchArmy:
                    # then we're still in second launch.

                    # TODO if we recorded which turns they captured tiles on, we could subtract from this distance the count of tiles captured during second launch but BEFORE we reached cycle1Trail1DistLimitAkaStartArmy*2 turns from launch
                    if self.map.turn >= turnToRetraverseAndGetFurther:
                        maxExtraDist = self.map.turn - turnToRetraverseAndGetFurther + 1
                        maxExtraDist = min(maxExtraDist, tilesCapturedInAddlLaunches)
                        if maxDist > cycle1Trail1DistLimitAkaStartArmy + maxExtraDist:
                            maxDist = cycle1Trail1DistLimitAkaStartArmy + maxExtraDist
                            logbook.info(f'self.map.turn >= turnToRetraverseAndGetFurther {turnToRetraverseAndGetFurther}, maxDist = min(maxDist {maxDist}, cycle1Trail1DistLimitAkaStartArmy + maxExtraDist {cycle1Trail1DistLimitAkaStartArmy + maxExtraDist} ')
                            # then they cant be further away than their initial trail was as they could have retraversed.
                    elif trail1EndTurn < 44:
                        # then this is their second trail, but they don't have time to get further than original launch dist so, we can still limit by that..
                        if maxDist > cycle1Trail1DistLimitAkaStartArmy:
                            logbook.info(f'Preferring cycle1Trail1DistLimitAkaStartArmy {cycle1Trail1DistLimitAkaStartArmy} over existing maxDist {maxDist} because turn < 44')
                            maxDist = cycle1Trail1DistLimitAkaStartArmy
                    else:
                        logbook.info(f'because of weird nonstandard launch, they may be full retraversing, so FORCING distance to their tilecount {p.tileCount}')
                        maxDist = p.tileCount
                else:
                    if self.map.turn <= 50:
                        # otherwise, they've been capturing tiles, meaning we can limit by the max of either original launch limit or their max second launch limit
                        if maxDist > max(tilesCapturedInAddlLaunches, cycle1Trail1DistLimitAkaStartArmy):
                            logbook.info(f'because turn <= 50 and late launch, we can limit by the max of tilesCapturedInAddlLaunches {tilesCapturedInAddlLaunches} and cycle1Trail1DistLimitAkaStartArmy {cycle1Trail1DistLimitAkaStartArmy}, down from {maxDist}')
                            maxDist = max(tilesCapturedInAddlLaunches, cycle1Trail1DistLimitAkaStartArmy)
                    else:
                        # otherwise, they've had plenty of time
                        if maxDist > tilesCapturedInAddlLaunches + cycle1Trail1DistLimitAkaStartArmy:
                            logbook.info(f'we can limit by the max of tilesCapturedInAddlLaunches {tilesCapturedInAddlLaunches} + cycle1Trail1DistLimitAkaStartArmy {cycle1Trail1DistLimitAkaStartArmy}, down from {maxDist}')
                            maxDist = tilesCapturedInAddlLaunches + cycle1Trail1DistLimitAkaStartArmy

                # can never limit shorter than the original furthest tiles in case we just found that instead of a subsequent trail.
                if maxDist < cycle1Trail1DistLimitAkaStartArmy:
                    logbook.info(f'increasing max to cycle1Trail1DistLimitAkaStartArmy {cycle1Trail1DistLimitAkaStartArmy} up from {maxDist} because can never limit shorter than the original furthest tiles in case we just found that instead of a subsequent trail.')
                    maxDist = cycle1Trail1DistLimitAkaStartArmy
            else:
                if maxDist > cycle1Trail1DistLimitAkaStartArmy:
                    logbook.info(
                        f'havent had time for additional launches so limiting by to cycle1Trail1DistLimitAkaStartArmy {cycle1Trail1DistLimitAkaStartArmy} down from {maxDist}')
                    maxDist = cycle1Trail1DistLimitAkaStartArmy

        # only run the 'distance' emerger if the tile clearly was them moving (and not an old trail).
        if (tile.army > 2 and self.map.turn < 100) or (tile.army > 1 and self.map.turn < 50) or tile.was_visible_last_turn():
            limitByRawStandingArmy = self.get_emergence_max_depth_to_general_or_none(p.index, tile, emergenceAmount)
            if limitByRawStandingArmy is not None and maxDist > limitByRawStandingArmy:
                logbook.info(f'WHOO LIMITING PLAYER {p.index} GENERAL BY {limitByRawStandingArmy} BASED ON SHEER STANDING ARMY EMERGENCE AT {tile}')
                # this function doesn't expect you to include the emerging tile, where our calculation above does.
                maxDist = limitByRawStandingArmy

        increaseEmergence = self.map.turn < 51 or maxDist < 15
        if len(self.uneliminated_emergence_events[p.index]) == 0 or (len(self.uneliminated_emergence_events[p.index]) == 1 and self.uneliminated_emergence_events[p.index].get(tile, 0) > maxDist):
            # logbook.info(f'throwing out p{p.index} emergences for the very first emergence, as we want to use the dist limiter exclusively for first contact.')
            # self._reset_player_emergences(p.index)
            # tile.delta.unexplainedDelta = 0
            self.skip_emergence_tile_pathings.add(tile)
            if tile.delta.fromTile is not None:
                self.skip_emergence_tile_pathings.add(tile.delta.fromTile)

            increaseEmergence = True
            if p.index in self.large_first_emergence_weighted_players:
                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
                # the large-first-emergence tile-count flood already carries the
                # interior weighting; adding the small-army launch-distance ring on
                # top would re-anchor a 100+ tile opponent beside its frontier army.
                increaseEmergence = False

        logbook.info(f'running a gen position limiter for p{p.index} from {str(tile)} distance {maxDist}, incEmergence={increaseEmergence}')
        self._limit_general_position_to_within_tile_and_distance(p.index, tile, maxDist, alsoIncreaseEmergence=increaseEmergence, skipIfLongerThanExisting=True, emergenceAmount=emergenceAmount)

    def re_limit_gen_locations(self):
        for p, playerElims in enumerate(self.uneliminated_emergence_events):
            self.re_limit_player_gen_locations(p, playerElims)

    def re_limit_player_gen_locations(self, player: int, playerElimEvents: typing.Dict[Tile, int]) -> None:
        """Replay elimination events and rebuild their accumulated emergence distances."""
        # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_move_our_own_general_around_the_board_randomly - replayed emergence limits are enemy fog predictions and must not relimit authoritative friendly generals.
        if player == self.map.player_index or player in self.map.teammates:
            return

        # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
        # a captured player has no general left to locate, but their recorded
        # emergence events survive; replaying them shrinks the stale candidate
        # set to a single fog tile during the mass reveal and each replay is a
        # full-map BFS of pure waste.
        relimitPlayer = self.map.players[player]
        if relimitPlayer.dead or relimitPlayer.capturedBy is not None:
            return

        # UnitTests/test_EmergenceDistanceSums.py::EmergenceDistanceSumsTests.test_relimit_counts_full_distance_without_extending_elimination - keep the replay's sums local so a re-entrant over-elimination reset cannot replace or double-count the outer replay.
        distanceSums = EmergenceDistanceSums(
            distance_sum=MapMatrix(self.map, 0),
            reach_count=MapMatrix(self.map, 0),
            source_tiles=set())
        self.emergence_distance_sums_by_player[player] = distanceSums
        for prevElimTile, prevElimDist in playerElimEvents.items():
            cityPerfectInfo = prevElimTile in self.uneliminated_emergence_event_city_perfect_info[player]
            logbook.info(f'RE-eliminating p{player} t{prevElimTile} d{prevElimDist}, perfectCity{cityPerfectInfo}')
            self._limit_general_position_to_within_tile_and_distance(
                player,
                prevElimTile,
                prevElimDist,
                alsoIncreaseEmergence=False,
                overrideCityPerfectInfo=cityPerfectInfo,
                bypass2v2Partner=True,
                distanceSums=distanceSums)
            distanceSums.source_tiles.add(prevElimTile)
        self.emergence_distance_sums_by_player[player] = distanceSums
        # Re-evaluate confidence-floor candidates on the rebuilt post-replay
        # state (no-ops for players disabled by an over-elimination reset).
        self.eliminate_low_confidence_general_positions(player)

    # UnitTests/test_EmergenceDistanceSums.py::EmergenceDistanceSumsTests.test_discovered_neutral_wall_blocks_sources - keep source and limiter traversal blockers identical.
    def _should_stop_general_emergence_bfs(
            self,
            tile: Tile,
            everOwned: set[Tile],
            hasPerfectInfoOfPlayerCities: bool,
            blockDiscoveredEnemyFor: int = -1) -> bool:
        """Apply the shared tile-blocking rules used by emergence distance searches."""
        if tile.discoveredAsNeutral and tile not in everOwned:
            return True
        # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
        # a general cannot path through land we can currently see belongs to
        # someone else; treat confirmed enemy tiles as traversal blockers when
        # the caller opts in (capture-reveal distance bounds).
        if (blockDiscoveredEnemyFor != -1
                and tile.discovered
                and tile.player >= 0
                and tile.player != blockDiscoveredEnemyFor
                and tile not in everOwned):
            return True
        return (
            (tile.isCostlyNeutralCity and (tile.visible or hasPerfectInfoOfPlayerCities))
            or tile.isMountain
            or (tile.isUndiscoveredObstacle and hasPerfectInfoOfPlayerCities)
            or tile.isGeneral)

    def _accumulate_emergence_source_distances(
            self,
            player: int,
            source: Tile,
            distanceSums: EmergenceDistanceSums) -> None:
        """Accumulate true BFS distances from one emergence source into the matrices."""
        uneliminatedEvents = self.uneliminated_emergence_events[player]
        if source in uneliminatedEvents:
            hasPerfectInfoOfPlayerCities = (
                source in self.uneliminated_emergence_event_city_perfect_info[player])
        else:
            hasPerfectInfoOfPlayerCities = self.has_perfect_information_of_player_cities(player)
        everOwned = self.tiles_ever_owned_by_player[player]

        sourceDistances = MapMatrix(self.map, 0)

        def accumulate(tile: Tile, bfsDist: int) -> bool:
            """Record this source's true distance before applying its traversal blockers."""
            tileIndex = tile.tile_index
            distanceSums.distance_sum.raw[tileIndex] += bfsDist + 1
            distanceSums.reach_count.raw[tileIndex] += 1
            sourceDistances.raw[tileIndex] = bfsDist + 1
            return self._should_stop_general_emergence_bfs(
                tile,
                everOwned,
                hasPerfectInfoOfPlayerCities)

        startingTiles = {
            movable
            for movable in source.movable
            if not movable.isObstacle
        }
        SearchUtils.breadth_first_foreach_dist_fast_free_swamp_no_default_skip(
            self.map,
            startingTiles,
            len(self.map.tiles_by_index),
            accumulate)
        distanceSums.source_distances[source] = sourceDistances

    # UnitTests/test_EmergenceDistanceSums.py::EmergenceDistanceSumsTests.test_accessor_adds_sources_and_rebuilds_after_removal - update on source additions and rebuild after any removal.
    def get_emergence_distance_sums(self, player: int) -> EmergenceDistanceSums:
        """Return emergence distance sums matching the player's current source tiles."""
        sourceTiles = (
            set(self.uneliminated_emergence_events[player].keys())
            | self.unrecaptured_emergence_events[player])
        distanceSums = self.emergence_distance_sums_by_player[player]
        if sourceTiles == distanceSums.source_tiles:
            return distanceSums

        if distanceSums.source_tiles < sourceTiles:
            missingSources = sourceTiles - distanceSums.source_tiles
            for source in missingSources:
                self._accumulate_emergence_source_distances(player, source, distanceSums)
                distanceSums.source_tiles.add(source)
            return distanceSums

        distanceSums.distance_sum.raw = [0] * len(self.map.tiles_by_index)
        distanceSums.reach_count.raw = [0] * len(self.map.tiles_by_index)
        distanceSums.source_tiles.clear()
        distanceSums.source_distances.clear()
        for source in sourceTiles:
            self._accumulate_emergence_source_distances(player, source, distanceSums)
            distanceSums.source_tiles.add(source)
        return distanceSums

    # UnitTests/test_EmergenceDistanceSums.py::EmergenceDistanceSumsTests.test_bonus_matrix_formula_and_disable_flag - use the neutral-distance contribution for every source that cannot reach a tile.
    def build_emergence_distance_bonus_matrix(
            self,
            player: int,
            expectedGeneralDistance: int) -> MapMatrixInterface[float]:
        """Build the emergence distance-sum bonus for every map tile."""
        bonusMatrix = MapMatrix(self.map, 0.0)
        if not EMERGENCE_DISTANCE_BONUS_ENABLED:
            return bonusMatrix

        distanceSums = self.get_emergence_distance_sums(player)
        sourceCount = len(distanceSums.source_tiles)
        if sourceCount == 0:
            return bonusMatrix

        expectedDistanceSum = expectedGeneralDistance * sourceCount
        for tile in self.map.tiles_by_index:
            tileIndex = tile.tile_index
            reachCount = distanceSums.reach_count.raw[tileIndex]
            effectiveSum = (
                distanceSums.distance_sum.raw[tileIndex]
                + (sourceCount - reachCount) * expectedGeneralDistance)
            bonusMatrix.raw[tileIndex] = max(
                0,
                expectedDistanceSum - effectiveSum) ** EMERGENCE_DISTANCE_BONUS_EXPONENT
        return bonusMatrix

    # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - weight each emergence source by the enemy's city count at its event turn; pre-city emergences carry the strongest directional evidence.
    def build_emergence_path_source_weights(
            self,
            player: int,
            cityContestationHistory: typing.Dict[Tile, typing.List[CityOwnershipTransfer]]) -> typing.Dict[Tile, float]:
        """Weight each emergence source by the player's city count at the event's estimated turn."""
        uneliminated = self.uneliminated_emergence_events[player]
        sources = set(uneliminated.keys()) | self.unrecaptured_emergence_events[player]
        weights: typing.Dict[Tile, float] = {}
        if len(sources) == 0:
            return weights
        launchTiming = self.player_launch_timings[player]
        for source in sources:
            storedLimit = uneliminated.get(source)
            if storedLimit is None:
                weights[source] = EMERGENCE_PATH_CONSISTENCY_UNRECAPTURED_WEIGHT
                continue
            estimatedEventTurn = launchTiming + storedLimit
            citiesAtEvent = 0
            for transfers in cityContestationHistory.values():
                ownerAtEvent = -1
                for transfer in transfers:
                    if transfer.turn > estimatedEventTurn:
                        break
                    ownerAtEvent = transfer.player
                if ownerAtEvent == player:
                    citiesAtEvent += 1
            weights[source] = EMERGENCE_PATH_CONSISTENCY_CITY_DECAY ** citiesAtEvent
        return weights

    # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - emergences should lie on shortest paths from the enemy general toward us; candidates whose routes to us bypass the observed emergences get a soft penalty.
    def build_emergence_path_consistency_penalty_matrix(
            self,
            player: int,
            sourceWeights: typing.Dict[Tile, float],
            distanceToOurGeneral: MapMatrixInterface[int],
            expectedGeneralDistance: int) -> MapMatrixInterface[float]:
        """
        Build a per-tile 'off-route' penalty: for each emergence source, how far off the candidate's
        shortest route to our general the emergence lies (dist(candidate, source) + dist(source, us)
        - dist(candidate, us)), weighted by the source's city-era weight and normalized by the
        candidate's distance to our general. Lower is better; unexplained emergences penalize.
        """
        penaltyMatrix = MapMatrix(self.map, 0.0)
        if not EMERGENCE_PATH_CONSISTENCY_ENABLED:
            return penaltyMatrix

        distanceSums = self.get_emergence_distance_sums(player)
        if len(distanceSums.source_tiles) == 0:
            return penaltyMatrix

        unreachableDistance = expectedGeneralDistance * 2
        for source, sourceWeight in sourceWeights.items():
            if sourceWeight <= 0:
                continue
            sourceDistances = distanceSums.source_distances.get(source)
            if sourceDistances is None:
                continue
            sourceToUs = distanceToOurGeneral.raw[source.tile_index]
            if sourceToUs >= 900:
                sourceToUs = unreachableDistance
            for tile in self.map.tiles_by_index:
                tileIndex = tile.tile_index
                candidateToUs = distanceToOurGeneral.raw[tileIndex]
                if candidateToUs >= 900:
                    continue
                sourceDistance = sourceDistances.raw[tileIndex]
                if sourceDistance <= 0:
                    sourceDistance = expectedGeneralDistance
                detour = sourceDistance + sourceToUs - candidateToUs
                if detour > 0:
                    penaltyMatrix.raw[tileIndex] += (
                        sourceWeight * detour / max(1, candidateToUs))
        return penaltyMatrix

    def _handle_flipped_discovered_as_neutrals(self):
        with self.perf_timer.begin_move_event('handling discovered-as-neutral'):
            alreadyRan = set()

            for tile in self._flipped_tiles:
                # this doesn't seem right...? Why is this here...?
                if tile.delta.lostSight:
                    for adj in tile.adjacents:
                        if adj.delta.lostSight and tile.player != -1:
                            self.tiles_ever_owned_by_player[tile.player].add(adj)

            for tile in self._flipped_tiles:
                if tile.player == -1 and not tile.isMountain and not tile.isCity and tile.delta.discovered and tile not in alreadyRan:
                    alreadyRan.add(tile)
                    self.tile_discovered_neutral(tile)

            for tile in self._flipped_tiles:
                for adj in tile.adjacents:
                    if adj.player == -1 and not adj.isMountain and not adj.isCity and adj.delta.discovered and adj not in alreadyRan:
                        alreadyRan.add(adj)
                        self.tile_discovered_neutral(adj)

            if len(alreadyRan) > 0:
                with self.perf_timer.begin_move_event(f'gen re-limit for {len(alreadyRan)} alreadyRan'):
                    self.re_limit_gen_locations()

    def _limit_general_position_to_within_tile_and_distance(
            self,
            player: int,
            tile: Tile,
            maxDist: int,
            alsoIncreaseEmergence: bool = True,
            skipIfLongerThanExisting: bool = False,
            overrideCityPerfectInfo: bool | None = None,
            emergenceAmount: int = -1,
            bypass2v2Partner: bool = False,
            distanceSums: EmergenceDistanceSums | None = None) -> None:

        # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_not_transfer_gather_queue_when_we_capture_enemy
        # our own capture produces unexplained deltas attributed to us (halved
        # transferred armies, the captured general's combat remainder); those
        # are accounting artifacts, not emergences, and our own general is
        # always visible anyway. Same guard as re_limit_player_gen_locations.
        if player == self.map.player_index or player in self.map.teammates:
            return

        if not bypass2v2Partner and self.map.is_2v2:
            teammates = self.map.get_teammates_no_self(player)
            for teammate in teammates:
                if not self.map.players[teammate].dead:
                    allyMaxDist = maxDist + MAX_ALLY_SPAWN_DISTANCE
                    logbook.info(f'ALSO limiting ally {teammate} to distance {allyMaxDist} from {tile}')
                    self._limit_general_position_to_within_tile_and_distance(
                        teammate,
                        tile,
                        allyMaxDist,
                        alsoIncreaseEmergence,
                        skipIfLongerThanExisting,
                        overrideCityPerfectInfo,
                        emergenceAmount,
                        bypass2v2Partner=True,
                    )

        playerUnelim = self.uneliminated_emergence_events[player]
        existingLimit = playerUnelim.get(tile, None)

        if existingLimit is not None and existingLimit <= maxDist:
            if skipIfLongerThanExisting:
                logbook.info(f'bypassing {str(tile)} @ dist {maxDist} because it is longer or equal to existing limit for that tile at dist {existingLimit}')
                return

        if emergenceAmount == -1 and len(playerUnelim) == 0:
            emergenceAmount = max(20, 5000 / self.map.turn)
            # emergenceAmount = max(20, self.map.turn / 2)

        elims = self._limit_general_position_to_within_tiles_and_distance(
            player,
            [tile],
            maxDist,
            alsoIncreaseEmergence,
            overrideCityPerfectInfo=overrideCityPerfectInfo,
            emergenceAmount=emergenceAmount,
            distanceSums=distanceSums)
        shouldSave = elims > 0 or len(playerUnelim) < 3

        if shouldSave and (existingLimit is None or existingLimit > maxDist):
            logbook.info(f'including new elim p{player} {str(tile)} at dist {maxDist} which eliminated {elims}')
            playerUnelim[tile] = maxDist
            cityPerfectInfo = overrideCityPerfectInfo
            if cityPerfectInfo is None:
                cityPerfectInfo = self.has_perfect_information_of_player_cities(player)
            if cityPerfectInfo:
                self.uneliminated_emergence_event_city_perfect_info[player].add(tile)
            else:
                self.uneliminated_emergence_event_city_perfect_info[player].discard(tile)

        if elims > 0:
            self._check_over_elimination(player)

    def _limit_general_position_to_within_tiles_and_distance(
            self,
            player: int,
            tiles: typing.List[Tile],
            maxDist: int,
            alsoIncreaseEmergence: bool = True,
            overrideCityPerfectInfo: bool | None = None,
            emergenceAmount: int = -1,
            dontCountSwamps: bool = True,
            distanceSums: EmergenceDistanceSums | None = None,
            blockDiscoveredEnemyTiles: bool = False) -> int:
        """Limit candidates and optionally accumulate unbounded source distances."""
        # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
        # this is called directly from the flipped-tiles reFogLand path which can
        # still pick up our own index via undiscovered-neighbor bookkeeping; our
        # own general is always visible so there is nothing to bound. Same guard
        # as _limit_general_position_to_within_tile_and_distance.
        if player == self.map.player_index or player in self.map.teammates:
            return 0
        validSet = set()

        # ONLY USE FOR EMERGENCE
        launchDist = self.player_launch_timings[player] // 2 + 1
        launchDist = max(9, launchDist)
        emFactor = 50
        divOffset = 1

        if self.map.turn > 50:
            emFactor = 50
            divOffset = 3

        if emergenceAmount != -1 and self.map.turn > 50:
            emFactor = emergenceAmount * 3

        hasPerfectInfoOfPlayerCities = overrideCityPerfectInfo
        if hasPerfectInfoOfPlayerCities is None:
            hasPerfectInfoOfPlayerCities = self.has_perfect_information_of_player_cities(player)

        validPositions = self.valid_general_positions_by_player[player]
        emgMap = self.emergenceLocationMap[player]
        everOwned = self.tiles_ever_owned_by_player[player]

        # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - re-limit replays are single-source; record that source's distances for the path-consistency penalty.
        singleSourceDistances: MapMatrixInterface[int] | None = None
        if distanceSums is not None and len(tiles) == 1:
            singleSourceDistances = MapMatrix(self.map, 0)
            distanceSums.source_distances[tiles[0]] = singleSourceDistances

        def limiter(t: Tile, dist: int) -> bool:
            tileIndex = t.tile_index
            if distanceSums is not None:
                distanceSums.distance_sum.raw[tileIndex] += dist + 1
                distanceSums.reach_count.raw[tileIndex] += 1
                if singleSourceDistances is not None:
                    singleSourceDistances.raw[tileIndex] = dist + 1
            if dist <= maxDist - 1:
                if validPositions.raw[tileIndex]:
                    validSet.add(tileIndex)
                    if alsoIncreaseEmergence:
                        launchDistDiff = abs(launchDist - dist)
                        launchDistFactor = (divOffset + launchDistDiff)
                        launchEmergence = emFactor // launchDistFactor
                        emgMap.raw[tileIndex] += launchEmergence
            return self._should_stop_general_emergence_bfs(
                t,
                everOwned,
                hasPerfectInfoOfPlayerCities,
                blockDiscoveredEnemyFor=player if blockDiscoveredEnemyTiles else -1)

        searchDepth = maxDist - 1
        if distanceSums is not None:
            searchDepth = len(self.map.tiles_by_index)

        starting = set()
        for tile in tiles:
            for movable in tile.movable:
                if movable.isObstacle:
                    continue
                starting.add(movable)

        if dontCountSwamps:
            SearchUtils.breadth_first_foreach_dist_fast_free_swamp_no_default_skip(
                self.map,
                [t for t in starting],
                searchDepth,
                limiter)
        else:
            SearchUtils.breadth_first_foreach_dist_fast_no_default_skip(
                self.map,
                [t for t in starting],
                searchDepth,
                limiter)

        if len(validSet) == 0:
            if BYPASS_TIMEOUTS_FOR_DEBUGGING:
                raise AssertionError('we produced an invalid general position restriction with 0 valid tiles.')
            else:
                logbook.error('we produced an invalid general position restriction with 0 valid tiles.')
                self._check_over_elimination(player)
                return 0

        elims = 0
        for t in self.map.tiles_by_index:
            if t.tile_index not in validSet and validPositions.raw[t.tile_index]:
                # logbook.info(f'elimin')
                elims += 1
                validPositions.raw[t.tile_index] = False
                if elims < 5:
                    logbook.info(f'elim {elims} was {str(t)} (will stop logging at 5)')

        return elims

    def _initialize_viable_general_positions(self):
        ourGens = [self.map.generals[self.map.player_index]]
        self.seen_player_lookup[self.map.player_index] = True
        for teammate in self.map.teammates:
            if self.map.generals[teammate] is not None:
                ourGens.append(self.map.generals[teammate])
            self.seen_player_lookup[teammate] = True

        for p in self.map.players:
            mm = self.valid_general_positions_by_player[p.index]

            if p.general is not None:
                mm.add(p.general)
                continue

            validTiles = self.map.valid_spawns
            if validTiles is None:
                validTiles = self.map.get_all_tiles()

            for tile in validTiles:
                if tile.isObstacle or tile.isCity:
                    continue

                if tile.visible:
                    continue

                if tile.discovered:
                    continue

                if tile.isSwamp:
                    continue

                if tile.isDesert:
                    continue

                mm.raw[tile.tile_index] = True

        for p, general in enumerate(self.map.generals):
            if general is None:
                continue

            distances = self.map.distance_mapper.get_tile_dist_matrix(general)

            for player in self.map.players:
                mm = self.valid_general_positions_by_player[player.index]
                if self.map.is_player_on_team_with(general.player, player.index):
                    mm.discard(general)
                    continue

                for tile in self.map.get_all_tiles():
                    dist = self.map.manhattan_dist(tile, general)

                    if dist < self.min_spawn_distance:  # spawns are manhattan distance
                        mm.discard(tile)
                        continue

                    if distances[tile] == 1000 and not self.map.is_custom_map:
                        mm.discard(tile)

        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_legacy_resume_without_island_ids_disables_fairness - island_ids marks maps written after the bot's 2026-05-06 serializer change, which followed the server's 2025-11-22 fair-spawn overhaul.
        if not self.spawn_fairness_active:
            self.spawn_fairness_initialized = True
        elif (not self.map.resume_data
              and not self.map.resume_data_is_txtmap):
            self.initialize_spawn_fairness_weights()
        else:
            hasSavedSpawnFairness = any(
                key.endswith('SpawnFairness')
                for key in self.map.resume_data)
            if hasSavedSpawnFairness or 'island_ids' in self.map.resume_data:
                self.spawn_fairness_initialized = False
            else:
                self.disable_spawn_fairness_for_legacy_resume()

    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_legacy_resume_without_island_ids_disables_fairness - clear stale matrices and restore any starts eliminated before legacy resume data was recognized.
    def disable_spawn_fairness_for_legacy_resume(
            self,
            restore_eliminated_positions: bool = True) -> None:
        """Disable legacy fairness and undo its candidate removals when needed."""
        enemyPlayer = 1 - self.map.player_index
        if restore_eliminated_positions:
            for tile in self.spawn_fairness_eliminated_tiles_by_player[enemyPlayer]:
                self.valid_general_positions_by_player[enemyPlayer].raw[
                    tile.tile_index] = True
        self.spawn_fairness_eliminated_tiles_by_player[enemyPlayer].clear()
        for weights in self.spawn_fairness_weights_by_player:
            weights.raw[:] = [1.0] * len(self.map.tiles_by_index)
        if (self._is_spawn_fairness_active()
                and not self.spawn_fairness_legacy_notice_logged):
            logbook.info(
                'Disabling spawn fairness for legacy resume without island_ids')
            self.spawn_fairness_legacy_notice_logged = True
        self.spawn_fairness_active = False
        self.spawn_fairness_initialized = True

    def _reset_spawn_fairness_eliminated_tiles(self, player: int) -> None:
        """Forget the transient candidate removals before rebuilding a matrix."""
        self.spawn_fairness_eliminated_tiles_by_player[player].clear()

    def find_territory_bisection_paths(self, targetPlayer: int) -> typing.Tuple[MapMatrixInterface[bool], MapMatrixInterface[int], typing.List[Path]]:
        bisectPaths = []

        bisectCandidates = MapMatrix(self.map, False)
        bisectDistances = MapMatrix(self.map, 100)

        # bfs from all known enemy tiles

        everPlayerTiles = self.tiles_ever_owned_by_player[targetPlayer]
        playerValid = self.valid_general_positions_by_player[targetPlayer]

        enemyBisectableStart = list(everPlayerTiles)

        def foreachFunc(t: Tile, d: int) -> bool:
            bisectDistances[t] = d

            if d > 3 and not t.discovered and playerValid[t]:
                bisectCandidates[t] = True

            if t.discoveredAsNeutral:
                return True  # dont bother routing through invisible stuff that can't be part of an original general constriction
            if t.visible and not t in everPlayerTiles:
                return True  # don't bother routing through visible stuff that was never theirs
            return False

        SearchUtils.breadth_first_foreach_dist(self.map, enemyBisectableStart, 150, foreachFunc)

        startTiles = {}
        for tile in self.map.players[self.map.player_index].tiles:
            startTiles[tile] = ((0, 100, 0, 0, None), 0)

        def valFunc(curTile, curPrio):
            (
                dist,
                negBisectDistAvg,
                negBisectDistSum,
                negBisects,
                fromTile
            ) = curPrio

            if dist == 0:
                return None

            return negBisects

        def prioFunc(nextTile, lastPrio):
            (
                dist,
                negBisectDistAvg,
                negBisectDistSum,
                negBisects,
                fromTile
            ) = lastPrio

            dist += 1
            if bisectCandidates[nextTile]:
                negBisectDistSum -= bisectDistances[nextTile]
                negBisects -= 1
                negBisectDistAvg = negBisectDistSum / dist

            return dist, negBisectDistAvg, negBisectDistSum, negBisects, nextTile

        def skipFuncDynamic(tile: Tile, prioObj):
            (
                dist,
                negBisectDistAvg,
                negBisectDistSum,
                negBisects,
                fromTile
            ) = prioObj
            if dist > 2 and tile.visible and not self.map.is_player_on_team_with(tile.player, targetPlayer):
                return True

            if not tile.discovered and not bisectCandidates[tile]:
                return True

            # if fromTile is not None:
            #     movingAwayFromUs = self.map.get_distance_between(self.general, tile) > self.map.get_distance_between(self.general, fromTile)
            #     movingAwayOrParallelToEn = self.map.get_distance_between(self.general, tile) > self.map.get_distance_between(self.general, fromTile)

        results = SearchUtils.breadth_first_dynamic_max_per_tile_global_visited(self.map, startTiles, valueFunc=valFunc, priorityFunc=prioFunc, skipFunc=skipFuncDynamic)

        logbook.info(f'BISECTOR FOUND {len(results)} BISECT PATHS...?')

        bestCandidates = HeapQueue()

        for startTile, resultPath in results.items():
            distance = resultPath.length
            bisectDistSum = 0
            bisects = 0
            for tile in resultPath.tileList:
                if bisectCandidates[tile]:
                    bisectDistSum += bisectDistances[tile]
                    bisects += 1

            logbook.info(f'bisect candidate bisects{bisects}, bisectDistSum{bisectDistSum}, {str(resultPath)}')

            if bisects == 0:
                continue

            bisectDistAvg = bisectDistSum / bisects

            bestCandidates.put((bisectDistAvg, resultPath))

        bannedTiles = set()
        while bestCandidates.queue:
            (avg, path) = bestCandidates.get()

            skip = False
            for tile in path.tileList:
                if tile in bannedTiles:
                    skip = True
                    break

            if skip:
                continue

            for tile in path.tileList:
                bannedTiles.add(tile)

            logbook.info(f'bisect included bisectAvg{avg}, {str(path)}')

            bisectPaths.append(path)

        return bisectCandidates, bisectDistances, bisectPaths

    def has_perfect_information_of_player_cities(self, player: int, overrideCities: int | None = None) -> bool:
        mapPlayer = self.map.players[player]
        realCities = where(mapPlayer.cities, lambda c: c.discovered)
        cityCount = overrideCities
        if cityCount is None:
            cityCount = mapPlayer.cityCount

        return len(realCities) >= cityCount - 1

    def _move_unclaimed_fog_hypothesis(
            self,
            army: Army,
            nextTile: Tile,
            trackingArmies: typing.Dict[Tile, Army] | None = None,
            path: Path | None = None,
    ) -> None:
        """
        Advances an entangled hypothesis that is not the canonical materialized land claim.
        These branches must retain their internal location and value without writing ownership,
        trailing 1s, or capture damage into playerMap; writing every alternative fabricates
        mutually-exclusive enemy land.

        @param army: the non-materialized entangled hypothesis to move.
        @param nextTile: the hidden tile the hypothesis steps onto.
        @param trackingArmies: optional same-turn tracking map to rekey with the hypothesis.
        @param path: optional expected path whose consumed first step should be removed.
        """
        oldTile = army.tile
        existingArmy = self.armies.get(nextTile)
        if existingArmy is not None and existingArmy is not army:
            # A collision means this alternative can no longer be interpreted as a distinct
            # unclaimed location for the original stack. Drop only this branch; canonical and
            # sibling hypotheses remain available to explain the real army.
            self.scrap_army(army, scrapEntangled=False)
            return

        self.armies.pop(oldTile, None)
        if trackingArmies is not None:
            trackingArmies.pop(oldTile, None)
        army.update_tile(nextTile)
        self.armies[nextTile] = army
        if trackingArmies is not None:
            trackingArmies[nextTile] = army
        if path is not None:
            path.remove_start()

    def try_split_fogged_army_back_into_fog(self, army: Army, trackingArmies: typing.Dict[Tile, Army]):
        potential = []
        for adj in army.tile.movable:
            if not adj.visible and not adj.isMountain and not adj.isUndiscoveredObstacle:
                potential.append(adj)

        self.armies.pop(army.tile, None)
        trackingArmies.pop(army.tile, None)

        if len(potential) > 1:
            logbook.info(f"    Army {str(army)} IS BEING ENTANGLED BACK INTO THE FOG (last seen {army.last_seen_turn})")
            entangledArmies = army.get_split_for_fog(potential)
            canonicalFogTarget = potential[0]
            for i, fogBoi in enumerate(potential):
                logbook.info(
                    f"    Army {str(army)} entangled moved to {str(fogBoi)}")
                entangledArmies[i].claimsFogTile = fogBoi == canonicalFogTarget
                self._push_fogged_army_guess_back_to_fog_tile(entangledArmies[i], fogBoi, trackingArmies)

        elif len(potential) == 1:
            self._push_fogged_army_guess_back_to_fog_tile(army, potential[0], trackingArmies)

    def _push_fogged_army_guess_back_to_fog_tile(self, army: Army, fogTargetTile: Tile, trackingArmies: typing.Dict[Tile, Army]):
        self.fog_back_push_touched_tiles_this_turn.add(fogTargetTile)

        existingArmy = self.armies.get(fogTargetTile, None)
        if self.log_debug:
            logbook.info(
                f'FOG_BACK_PUSH_ATTEMPT turn={self.map.turn} moving={army} from={army.tile} target={fogTargetTile} '
                f'movingValue={army.value} movingEntangledValue={army.entangledValue} targetArmy={fogTargetTile.army} '
                f'targetPlayer={fogTargetTile.player} existing={existingArmy} '
                f'existingValue={existingArmy.value if existingArmy is not None else None} '
                f'existingEntangledValue={existingArmy.entangledValue if existingArmy is not None else None} '
                f'existingInMovingEntangled={existingArmy in army.entangledArmies if existingArmy is not None else None} '
                f'movingInExistingEntangled={army in existingArmy.entangledArmies if existingArmy is not None else None}')
        if existingArmy is not None:
            if existingArmy == army:
                existingArmy = None
            elif existingArmy in army.entangledArmies or army in existingArmy.entangledArmies:
                logbook.info(f"    Fog back-push discarded {str(army)} instead of moving into entangled army {str(existingArmy)}")
                existingArmy.last_moved_turn = self.map.turn - 1
                existingArmy.value = existingArmy.tile.army - 1
                if self.log_debug:
                    logbook.info(
                        f'FOG_PATH_TRACE_SET_LAST_MOVED turn={self.map.turn} context=fog_back_push_keep_existing '
                        f'army={existingArmy} tile={existingArmy.tile} value={existingArmy.value} '
                        f'newLastMoved={existingArmy.last_moved_turn} discardedArmy={army}')
                if self.log_debug:
                    logbook.info(
                        f'FOG_BACK_PUSH_ENTANGLED_COLLISION turn={self.map.turn} discarded={army} kept={existingArmy} '
                        f'keptTileArmy={existingArmy.tile.army} keptValueAfter={existingArmy.value} '
                        f'keptLastMoved={existingArmy.last_moved_turn}')
                self.scrap_army(army, scrapEntangled=False)
                return
            else:
                logbook.info(f"    Fog back-push discarded {str(army)} instead of merging into existing army {str(existingArmy)}")
                if self.log_debug:
                    logbook.info(
                        f'FOG_BACK_PUSH_EXISTING_COLLISION turn={self.map.turn} discarded={army} existing={existingArmy} '
                        f'existingTileArmy={existingArmy.tile.army} existingValue={existingArmy.value}')
                self.scrap_army(army, scrapEntangled=False)
                return

        oldTile = army.tile
        self.unaccounted_tile_diffs.pop(oldTile, None)
        self.unaccounted_tile_diffs.pop(fogTargetTile, None)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
        # non-canonical back-push branches are mutually-exclusive hypotheses too; advance them internally
        # without minting another enemy tile or trailing value for each alternative.
        if not army.claimsFogTile:
            self._move_unclaimed_fog_hypothesis(army, fogTargetTile, trackingArmies)
            if not army.scrapped:
                army.last_moved_turn = self.map.turn - 1
                for listener in self.notify_army_moved:
                    listener(army)
            return

        self.armies.pop(oldTile, None)
        trackingArmies.pop(oldTile, None)

        if oldTile.visible:
            army.record_fog_tile_revert(oldTile)
            # NEVER modify visible tile army values
            # oldTile.army = max(1, oldTile.army)
            army.mark_fog_tile_revert_post(oldTile)

        army.record_fog_tile_revert(fogTargetTile)
        if fogTargetTile.player != army.player and not fogTargetTile.discovered:
            fogTargetTile.isTempFogPrediction = True
        if fogTargetTile.player != army.player and not fogTargetTile.isGeneral:
            oldPlayer = self.map.players[fogTargetTile.player]
            if fogTargetTile in oldPlayer.tiles:
                oldPlayer.tiles.remove(fogTargetTile)
            if fogTargetTile not in self.map.players[army.player].tiles:
                self.map.players[army.player].tiles.append(fogTargetTile)
            fogTargetTile.player = army.player

        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_push_fog_army_further_into_fog - the pushed copy models the stack
        # having MOVED here, so it deposits its movable armies (value), not value + 1: the observed 1 left behind on the origin tile
        # plus a value+1 deposit totaled one more army than ever existed (46 -> 1 at source + 46 at target = 47), inflating every
        # pushed split copy by one relative to the stack's real size.
        fogTargetTile.army = max(1, army.value)
        army.mark_fog_tile_revert_post(fogTargetTile)
        army.update_tile(fogTargetTile)
        army.value = fogTargetTile.army - 1
        army.last_moved_turn = self.map.turn - 1
        if self.log_debug:
            logbook.info(
                f'FOG_PATH_TRACE_SET_LAST_MOVED turn={self.map.turn} context=fog_back_push_move '
                f'army={army} tile={army.tile} value={army.value} newLastMoved={army.last_moved_turn}')
        trackingArmies[fogTargetTile] = army
        self.armies[fogTargetTile] = army
        if self.log_debug:
            logbook.info(
                f'FOG_BACK_PUSH_MOVED turn={self.map.turn} army={army} oldTile={oldTile} target={fogTargetTile} '
                f'oldTileArmyAfter={oldTile.army} targetArmyAfter={fogTargetTile.army} valueAfter={army.value} '
                f'lastMoved={army.last_moved_turn}')
        for listener in self.notify_army_moved:
            listener(army)

    def update_track_threshold(self):
        tilesRankedByArmy = list(sorted(where(self.map.pathable_tiles, filter_func=lambda t: t.player != -1), key=lambda t: t.army))
        percentile = 96
        percentileIndex = percentile * len(tilesRankedByArmy) // 100
        tileAtPercentile = tilesRankedByArmy[percentileIndex]
        if tileAtPercentile.army - 1 > self.track_threshold:
            newTrackThreshold = tileAtPercentile.army - 1
            logbook.info(f'RAISING TRACK THRESHOLD FROM {self.track_threshold} TO {newTrackThreshold}')
            self.track_threshold = newTrackThreshold

    def _move_fogged_army_along_path(self, army: Army, path: Path | None, armyAlreadyPopped: bool = False):
        if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'FOG DEBUG: _move_fogged_army_along_path called for army {str(army)} path {str(path)}')

        isCompletePath = (
            path is None
            or path.start is None
            or path.start.next is None
            or path.start.next.tile is None
        )

        if isCompletePath:
            try:
                army.expectedPaths.remove(path)
            except:
                pass

        if isCompletePath or path.start.next.tile.visible:
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_STOP turn={self.map.turn} army={army} isCompletePath={isCompletePath} '
                    f'nextVisible={False if isCompletePath else path.start.next.tile.visible} '
                    f'tile={army.tile} tileArmyBefore={army.tile.army} valueBefore={army.value}')
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
            # unclaimed entangled branches intentionally sit on tiles whose playerMap value is not their
            # hypothesis value. Resyncing from tile.army here would collapse every such branch to a phantom -1/0
            # merely because its path reached the visibility boundary.
            if army.claimsFogTile:
                army.value = army.tile.army - 1
            if self.log_debug:
                logbook.info(f'FOG_PATH_STOP_VALUE_UPDATE turn={self.map.turn} army={army} valueAfter={army.value}')
            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog covers an entangled fog army that collides with a sibling and then stops on a visible path, leaving its old tile with army=1. That stopped zero-value tracker is not a real army and must not remain tracked.
            if army.value <= 0:
                self.scrap_army(army, scrapEntangled=False)

            return

        nextTile = path.start.next.tile
        if self.log_debug:
            logbook.info(
                f'FOG_PATH_MOVE_ATTEMPT turn={self.map.turn} army={army} from={army.tile} to={nextTile} '
                f'value={army.value} entangledValue={army.entangledValue} oldTileArmy={army.tile.army} '
                f'nextTileArmy={nextTile.army} nextTilePlayer={nextTile.player} path={path}')
        if not nextTile.visible:
            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Moving army {str(army)} from {army.tile} to fog tile {nextTile}')
                logbook.info(f'FOG DEBUG: Before move - army.value={army.value}, army.tile.army={army.tile.army}, nextTile.army={nextTile.army}, nextTile.player={nextTile.player}')

            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move:
            # non-canonical entangled branches must continue moving as internal hypotheses without
            # depositing mutually-exclusive ownership/trailing values into the fog reconstruction.
            if not army.claimsFogTile:
                self._move_unclaimed_fog_hypothesis(army, nextTile, path=path)
                return

            # CRITICAL FIX: Prevent army from moving into its own tile, which causes duplication
            if nextTile == army.tile:
                if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'FOG DEBUG: Army {str(army)} trying to move into its own tile {nextTile}, SKIPPING to prevent duplication')
                return

            try:
                existingArmy = self.armies[nextTile]
            except KeyError:
                existingArmy = None
            if existingArmy is not None and existingArmy == army:
                existingArmy = None

            if existingArmy is not None and DebugHelper.IS_DEBUGGING:
                logbook.info(f'FOG DEBUG: Found existing army at destination: {str(existingArmy)}')
            # if existingArmy is not None and army in existingArmy.entangledArmies:
            #     logbook.info(
            #         f"Refusing to move army {str(army)} into entangled brother {str(existingArmy)}")
            #     # do nothing
            #     return

            if not armyAlreadyPopped:
                self.armies.pop(army.tile, None)

            logbook.info(
                f"Moving fogged army {str(army)} along expected path {str(path)}")

            oldTile = army.tile
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_OLD_TILE_CLEAR turn={self.map.turn} army={army} oldTile={oldTile} '
                    f'oldTileArmyBefore={oldTile.army} cityBonus={self.map.is_city_bonus_turn} armyBonus={self.map.is_army_bonus_turn}')
            army.record_fog_tile_revert(oldTile)
            army.record_fog_tile_revert(nextTile)
            # NEVER modify visible tile army values
            if not oldTile.visible:
                oldTile.army = 1
                if self.map.is_city_bonus_turn and oldTile.isCity or oldTile.isGeneral:
                    oldTile.army += 1
                if self.map.is_army_bonus_turn:
                    oldTile.army += 1
            army.mark_fog_tile_revert_post(oldTile)
            if self.log_debug:
                logbook.info(f'FOG_PATH_OLD_TILE_CLEARED turn={self.map.turn} army={army} oldTile={oldTile} oldTileArmyAfter={oldTile.army}')

            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Updated old tile {oldTile} army to {oldTile.army}')

            if existingArmy is not None:
                if existingArmy in army.entangledArmies:
                    logbook.info(f'entangled army collided with itself, scrapping the collision-mover {str(army)} in favor of {str(existingArmy)}')
                    existingArmy.last_moved_turn = self.map.turn - 1
                    existingArmy.value = existingArmy.tile.army - 1
                    if self.log_debug:
                        logbook.info(
                            f'FOG_PATH_TRACE_SET_LAST_MOVED turn={self.map.turn} context=fog_path_keep_existing '
                            f'army={existingArmy} tile={existingArmy.tile} value={existingArmy.value} '
                            f'newLastMoved={existingArmy.last_moved_turn} discardedArmy={army}')
                    if self.log_debug:
                        logbook.info(
                            f'FOG_PATH_ENTANGLED_COLLISION turn={self.map.turn} discarded={army} kept={existingArmy} '
                            f'keptTileArmy={existingArmy.tile.army} keptValueAfter={existingArmy.value} '
                            f'keptLastMoved={existingArmy.last_moved_turn}')
                    self.scrap_army(army, scrapEntangled=False)
                    if self.log_debug:
                        logbook.info(
                            f'FOG_PATH_ENTANGLED_COLLISION_AFTER_SCRAP turn={self.map.turn} discarded={army} '
                            f'discardedScrapped={army.scrapped} discardedTile={army.tile} discardedValue={army.value} '
                            f'kept={existingArmy} keptTile={existingArmy.tile} keptValue={existingArmy.value}')
                    return

            # if not oldTile.discovered:
            #     oldTile.player = -1
            #     oldTile.army = 0
            # NEVER modify visible tile army values
            if not nextTile.visible:
                if nextTile.player == army.player:
                    if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                        logbook.info(f'FOG DEBUG: nextTile {nextTile} belongs to same player, adding {army.value} to existing {nextTile.army}')
                    if self.log_debug:
                        logbook.info(
                            f'FOG_PATH_SAME_PLAYER_ADD turn={self.map.turn} army={army} nextTile={nextTile} '
                            f'nextTileArmyBefore={nextTile.army} addingValue={army.value} existingArmy={existingArmy}')
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_resolve_entangled_armies_from_fog_properly covers a fog-path army stepping
                    # into a tile the same turn an observed move already fully explained the incoming delta there. The non-entangled same-player tracker
                    # already on the tile is the consolidated stack; this mover is a redundant alternative hypothesis for it. Adding its speculative value
                    # again double-counted one stack (tile 105 where ~53 existed), which then minted a phantom v104 tracker next turn. Only grow the tile
                    # when unexplained incoming delta remains for this mover to claim (unexplainedDelta < 0 for a destination), or when no tracker already
                    # occupies the tile; otherwise merge_armies below collapses the redundant hypothesis without inflating the tile.
                    if existingArmy is None or nextTile.delta.unexplainedDelta < 0:
                        nextTile.army = nextTile.army + army.value
                    elif self.log_debug:
                        logbook.info(
                            f'FOG_PATH_SAME_PLAYER_ADD_SKIPPED_EXPLAINED turn={self.map.turn} army={army} nextTile={nextTile} '
                            f'nextTileArmy={nextTile.army} unexplainedDelta={nextTile.delta.unexplainedDelta} existingArmy={existingArmy}')
                else:
                    if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                        logbook.info(f'FOG DEBUG: nextTile {nextTile} belongs to enemy {nextTile.player}, subtracting {army.value} from existing {nextTile.army}')
                    if self.log_debug:
                        logbook.info(
                            f'FOG_PATH_DIFFERENT_PLAYER_SUB turn={self.map.turn} army={army} nextTile={nextTile} '
                            f'nextTileArmyBefore={nextTile.army} subtractingValue={army.value} nextTilePlayerBefore={nextTile.player}')
                    if nextTile.player != army.player and not nextTile.discovered:
                        nextTile.isTempFogPrediction = True
                    nextTile.army = nextTile.army - army.value
                if nextTile.army < 0:
                    nextTile.army = 0 - nextTile.army
                if not nextTile.isGeneral:
                    nextTile.player = army.player

            army.mark_fog_tile_revert_post(nextTile)
            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Updated next tile {nextTile} army to {nextTile.army}, player to {nextTile.player}')

            if existingArmy is not None:
                if existingArmy.player == army.player:
                    if existingArmy.value > army.value:
                        self.merge_armies(existingArmy, army, nextTile)
                    else:
                        self.merge_armies(army, existingArmy, nextTile)
                    return

            army.update_tile(nextTile)
            army.value = nextTile.army - 1
            if self.log_debug:
                logbook.info(
                    f'FOG_PATH_MOVE_COMPLETE turn={self.map.turn} army={army} oldTile={oldTile} nextTile={nextTile} '
                    f'oldTileArmyAfter={oldTile.army} nextTileArmyAfter={nextTile.army} valueAfter={army.value}')
            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Final army update - army {str(army)} now at {army.tile} with value {army.value}')
            self.armies[nextTile] = army
            path.remove_start()
            if self.log_debug and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'FOG DEBUG: Completed fog army movement for {str(army)}')
            return

    def try_find_army_sink(
            self,
            player: int,
            annihilatedFogArmy: int,
            tookNeutCity: bool
    ):
        """
        Tries to find a fog army sink for fog annihilation, and optionally converts it into a neutral city if the player just took one.

        @param player:
        @param annihilatedFogArmy:
        @param tookNeutCity:

        @return:
        """

        possibleArmies = []
        for army in self.armies.values():
            if army.player != player:
                continue
            if army.visible:
                continue

            possibleArmies.append(army)

        possibleArmies = list(sorted(possibleArmies, key=lambda a: abs(annihilatedFogArmy - a.value - 1) + self.map.get_distance_between(self.general, a.tile)))

        # likelyArmy = None

        for (fromRange, toRange) in [
            (0, 5),
            (5, 9),
            (9, 15),
            (-1, -1),
        ]:
            for army in possibleArmies:
                seenAgo = self.map.turn - army.last_seen_turn
                if fromRange == -1:
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_convert_city_capture_into_lost_army
                    # Armies minted on fog tiles keep last_seen_turn == 0 forever (see
                    # get_or_create_army_at), so seenAgo == map.turn and they can never
                    # satisfy the recency tiers above. Never-seen hypotheses are still
                    # live tracked beliefs, so admit them as the lowest-priority sink
                    # candidates instead of excluding them entirely.
                    if army.last_seen_turn != 0:
                        continue
                else:
                    if seenAgo >= toRange:
                        continue
                    if seenAgo < fromRange:
                        continue
                if tookNeutCity:
                    cutoff = min(14, 1 + seenAgo)
                    logbook.info(f"try_find_army_sink FINDING NEXT FOG CITY FOR PLAYER {player} for not-fog-city tile {str(army.tile)} (dist {cutoff})")
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_convert_city_capture_into_lost_army
                    # A real city capture is always an adjacent move onto the city, so prefer
                    # a tight-radius candidate search near the army's believed position with
                    # no wall-breach bias first. The wide emergence/wall-break-weighted search
                    # below can pick a distant high-value fog city over the real adjacent
                    # capture site (in that test, 2,2 over the real capture 0,11).
                    potentialCity = self.find_next_fog_city_candidate_near_tile(
                        player, army.tile, cutoffDist=min(4, cutoff), wallBreakWeight=0.0, doNotConvert=True)
                    if potentialCity is None:
                        potentialCity = self.find_next_fog_city_candidate_near_tile(player, army.tile, cutoffDist=cutoff)
                    if potentialCity is not None:
                        self.convert_fog_city_to_player_owned(potentialCity, player)
                        split = army.get_split_for_fog([army.tile, potentialCity])
                        ogArmySplit = split[0]
                        # likelyArmy = ogArmySplit
                        self.armies[army.tile] = ogArmySplit
                        army = split[1]
                        # army.tile.army = army.value + 1
                        army.path = Path()
                        army.update_tile(potentialCity)
                        potentialCity.army = max(1, army.value - annihilatedFogArmy)
                        army.value = max(0, army.value - annihilatedFogArmy)
                        army.tile.army = army.value + 1
                        for entangled in army.entangledArmies:
                            entangled.value = max(0, entangled.value - annihilatedFogArmy)
                            entangled.tile.army = entangled.value + 1
                        if self.log_debug:
                            logbook.info(
                                f'EXPECTED_PATH_DEBUG_CALL context=army_sink turn={self.map.turn} army={army} '
                                f'tile={army.tile} value={army.value} tileArmy={army.tile.army} '
                                f'visible={army.tile.visible} discovered={army.tile.discovered}')
                        army.expectedPaths = ArmyTracker.get_army_expected_path(self.map, army, self.general, self.player_targets, log_debug=self.log_debug)
                        self.armies[army.tile] = army
                        army.last_moved_turn = self.map.turn

                        return True

                    logbook.info(f"try_find_army_sink did not find fog city for {str(army.tile)}, reducing army by {annihilatedFogArmy} anyway.")
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_create_phantom_visible_army
                    # a co-claimed victim is skipped by the reduce; fall through to the next candidate.
                    if self._reduce_army_sink_for_fog_annihilation(army, annihilatedFogArmy):
                        return True

                else:
                    # likelyArmy = army
                    if self._reduce_army_sink_for_fog_annihilation(army, annihilatedFogArmy):
                        return True

        return False

    def _tile_claimed_by_other_live_army(
            self,
            tile: Tile,
            excludeArmies: typing.List[Army]
    ) -> bool:
        """
        Returns True when the fog tile's army belief is backed by a live tracked
        army outside the excluded set - either a dict-resident army seated on the
        tile or one of its entangled alternatives. Claimants only need to be
        resident in self.armies somewhere; they do not have to be keyed at this
        tile (self.armies holds at most one army per coordinate).

        @param tile: the tile whose claim backing is being checked.
        @param excludeArmies: the army/group the check is being done for; its own
            alternatives represent the same real army and never count as other claims.
        @return: True if another live army or alternative claims the tile.
        """
        for other in self.armies.values():
            if other.scrapped or other in excludeArmies:
                continue
            if other.tile == tile:
                return True
            for entangled in other.entangledArmies:
                if entangled.scrapped or entangled in excludeArmies:
                    continue
                if entangled.tile == tile:
                    return True
        return False

    def _reduce_army_sink_for_fog_annihilation(
            self,
            army: Army,
            annihilatedFogArmy: int
    ) -> bool:
        """
        Reduce a tracked fog army's value (and its tile belief) by the amount of
        fog army the player's team is believed to have lost to an unseen fight.

        @param army: the victim army chosen by try_find_army_sink.
        @param annihilatedFogArmy: the amount of army believed annihilated.
        @return: True when the reduce applied, False when the victim was skipped
            because its tile belief is co-claimed by other live armies (reducing
            one claimant cannot balance the books and corrupts a shared belief).
        """
        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_create_phantom_visible_army
        # The sink may only consume standing the victim's group itself
        # speculatively wrote onto the tile - recorded in fogTileReverts when a
        # hypothesis is pushed onto a fog tile. A victim whose tile belief is
        # NOT revert-owned is anchored to an external belief: a last-seen real
        # value, an observation, or another army's speculative claim. Grinding
        # it rewrites real knowledge and desyncs the tracker from a real stack
        # (stay-clones anchored on the observed 20-belief at 15,15 got reduced
        # to 17 by an unrelated 1-army annihilation while truth still showed 20).
        victimGroupOwnsBelief = army.tile in army.fogTileReverts
        if not victimGroupOwnsBelief:
            for entangled in army.entangledArmies:
                if entangled.tile == army.tile and army.tile in entangled.fogTileReverts:
                    victimGroupOwnsBelief = True
                    break
        if not victimGroupOwnsBelief:
            logbook.info(
                f'ARMY_SINK_SKIP_UNOWNED turn={self.map.turn} army={army} annihilatedFogArmy={annihilatedFogArmy} '
                f'tile={army.tile} tileArmy={army.tile.army}')
            return False
        # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_create_phantom_visible_army
        # A victim whose tile is co-claimed by other live armies/hypotheses is a
        # bad sink: the tile's belief does not come from this army alone, so
        # grinding the army down to 0 neither matches the belief nor the truth
        # (the real 20-stack on 15,15 was claimed by 3 independent trackers).
        if self._tile_claimed_by_other_live_army(army.tile, excludeArmies=[army]):
            logbook.info(
                f'ARMY_SINK_SKIP_COCLAIM turn={self.map.turn} army={army} annihilatedFogArmy={annihilatedFogArmy} '
                f'tile={army.tile} tileArmy={army.tile.army}')
            return False
        logbook.info(
            f'ARMY_SINK_REDUCE turn={self.map.turn} army={army} annihilatedFogArmy={annihilatedFogArmy} '
            f'tile={army.tile} tileArmyBefore={army.tile.army} valueBefore={army.value} '
            f'entangled={[f"{entangled.tile}:{entangled.value}" for entangled in army.entangledArmies]}')
        army.value -= annihilatedFogArmy
        if army.value < 0:
            army.value = 0
        army.tile.army = army.value + 1
        reducedSet: typing.List[Army] = [army]
        reducedSet.extend(army.entangledArmies)
        for entangled in army.entangledArmies:
            # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_create_phantom_visible_army
            # The alternative's value and tile belief may only be reduced when
            # this hypothesis itself produced that tile belief via a speculative
            # fog claim (recorded in fogTileReverts by move_army_into_fog /
            # back-push) and no other live army also claims the tile. An
            # alternative seated on a tile whose belief predates it - e.g. a
            # stay-clone left on a just-fogged origin tile - is anchored to a
            # shared belief other hypotheses and the last real observation also
            # hold; zeroing it killed the tracked stack on 15,15 even though the
            # real 20-stack was still there.
            if not entangled.tile.visible and entangled.tile in entangled.fogTileReverts and not self._tile_claimed_by_other_live_army(entangled.tile, excludeArmies=reducedSet):
                entangled.value = max(0, entangled.value - annihilatedFogArmy)
                entangled.tile.army = entangled.value + 1
                logbook.info(
                    f'ARMY_SINK_REDUCE_ENT turn={self.map.turn} entangled={entangled} '
                    f'tile={entangled.tile} tileArmyAfter={entangled.tile.army} valueAfter={entangled.value}')
        return True

    def _inc_slash_dec_fog_prediction_to_get_player_tile_count_right(
            self,
            playerIndex: int,
            playerExpectedFogTileCounts: typing.Dict[int, int],
            predictedGeneralLocation: Tile | None
    ):
        player = self.map.players[playerIndex]
        tileDiff = player.tileCount - len(player.tiles)

        # we should already have moved any fogged armies adjacent to neutrals for capture, I think? So if this is positive, we can't use fog armies for that...?
        if tileDiff > 0:
            with self.perf_timer.begin_move_event(f'ArmyTracker ++{tileDiff} fog land {playerIndex}'):
                playerExpectedFogTileCounts = playerExpectedFogTileCounts.copy()
                for tile in player.tiles:
                    if tile.visible:
                        continue
                    curCount = playerExpectedFogTileCounts.get(tile.army, None)
                    if curCount is None:
                        continue
                    if curCount > 1:
                        playerExpectedFogTileCounts[tile.army] = curCount - 1
                    else:
                        del playerExpectedFogTileCounts[tile.army]

                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
                # incremental growth must radiate only from the current evidence connector. Old
                # remnants are allowed to survive the rebuild, but they are not new fill origins;
                # otherwise stale tails keep growing independent blobs instead of the connected
                # emergence/general hypothesis.
                connectedTiles = set(self.connectedByPlayer[playerIndex])
                if len(connectedTiles) == 0:
                    connectedTiles = set(t for t in player.tiles)
                setTilesToConvert = set()
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_not_bleed_fog_land_through_mountains_or_churn:
                # the incremental fill used to pass an empty bannedTiles set, so its candidate BFS
                # freely pathed through visible neutral land, other players' visible territory, and
                # even our own territory, then converted fog tiles inside sealed mountain pockets
                # (12,6/13,6 in the fixture) that the enemy could only own by passing through tiles
                # we can see they do not own. Only currently-visible confirmed tiles wall off the
                # enemy's connectivity here: fogged discoveredAsNeutral tiles must stay traversable
                # because the enemy may legitimately have recaptured them since we saw them (the
                # full rebuild bans those too, but compensates by un-banning its spanning-tree
                # connector paths, which the incremental border fill does not build).
                bannedTiles = set()
                for t in self.map.get_all_tiles():
                    if t.visible and t.player != playerIndex:
                        bannedTiles.add(t)
                tempPredictions = self._fill_land_from_connected_tiles_for_player(
                    playerIndex,
                    bannedTiles,
                    connectedDark=set(t for t in connectedTiles if not t.visible),
                    connectedTiles=connectedTiles,
                    numStartTilesToFill=0,
                    numTilesToFillIn=tileDiff,
                    ourGen=self.general,
                    pathToPotentialEnGeneral=None,
                    playerExpectedFogTileCounts=playerExpectedFogTileCounts,
                    outputTilesToBeConverted=setTilesToConvert)
                self.map.players[player.index].tiles.extend(tempPredictions)

        elif tileDiff < 0:
            with self.perf_timer.begin_move_event(f'ArmyTracker -{tileDiff} fog land {playerIndex}'):
                # playerExpectedFogTileCounts = playerExpectedFogTileCounts.copy()
                # for tile in player.tiles:
                #     if tile.visible:
                #         continue
                #     curCount = playerExpectedFogTileCounts.get(tile.army, None)
                #     if curCount is None:
                #         continue
                #     if curCount > 1:
                #         playerExpectedFogTileCounts[tile.army] = curCount - 1
                #     else:
                #         del playerExpectedFogTileCounts[tile.army]

                removable = HeapQueue()
                for tile in player.tiles:
                    if tile.isTempFogPrediction:
                        removable.put((0 - self.map.distance_mapper.get_distance_between(self.general, tile), tile))

                while tileDiff < 0 and removable.queue:
                    (negDist, tile) = removable.get()
                    self.reset_temp_tile_marked(tile)
                    tileDiff += 1

                    self.map.players[player.index].tiles.remove(tile)

    def _build_fog_prediction_internal(
            self,
            player: int,
            playerExpectedFogTileCounts: typing.Dict[int, int],
            predictedGeneralLocation: Tile | None
    ):
        playerObj = self.map.players[player]
        if playerObj.dead:
            return

        ourGen = self.map.generals[self.map.player_index]

        bannedTiles, connectedTiles, coreConnected, pathToUnelim, genDistMap, maxGenReach = self.get_fog_connected_based_on_emergences(player, predictedGeneralLocation)
        self.connectedByPlayer[player] = connectedTiles
        self.coreConnectedByPlayer[player] = coreConnected
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_prune_dead_fog_land_prediction_on_empty_discovery:
        # get_fog_connected_based_on_emergences validates the prediction against current
        # valid_general_positions internally; apply the same check here so a just-disproved
        # location cannot re-enter as a fallback anchor.
        if len(coreConnected) == 0 and predictedGeneralLocation is not None and self.valid_general_positions_by_player[player][predictedGeneralLocation]:
            coreConnected.add(predictedGeneralLocation)
            connectedTiles.add(predictedGeneralLocation)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # snapshot the previous hypothesis before wiping it. The rebuild below keeps old tiles that
        # lie on the newly required connector, then keeps old remnants reachable from that connector
        # through old predictions only; disconnected tails from a stale general prediction are dropped
        # instead of surviving as random isolated enemy land.
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flow_fog_land_out_from_predicted_general_location:
        # continuation imports can contain painted temp ownership that is missing from the player
        # tile list. Rebuilding from the list alone leaves those orphaned one-tile specks on the map
        # until scoreboard cleanup reconstructs the list. Ownership on the map is the prediction being
        # rebuilt, so snapshot every tile owned by the player, not just list-registered tiles.
        existingPlayerTileSet = {tile for tile in self.map.get_all_tiles() if tile.player == player}
        existingPlayerTileSet.update(playerObj.tiles)
        existingPlayerTiles = sorted(existingPlayerTileSet, key=lambda t: t.tile_index)

        oldFogPredictionArmies: typing.Dict[Tile, int] = {}
        for tile in existingPlayerTiles:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
            # speculative fog cities are part of the old land hypothesis too. They often encode only a
            # possible wall crossing, not observed city evidence, so they must participate in the same
            # wipe/reuse pass as ordinary temp land instead of implicitly pinning the next connector.
            if tile.isTempFogPrediction and not tile.discovered and not tile.isGeneral:
                oldFogPredictionArmies[tile] = tile.army

        reusableOldFogTiles: typing.List[Tile] = []
        if len(oldFogPredictionArmies) > 0 and len(connectedTiles) > 0:
            connectedSeeds = sorted(connectedTiles, key=lambda t: t.tile_index)
            reusableSeen = set(connectedSeeds)
            reusableQueue = deque(connectedSeeds)
            for connectedTile in connectedSeeds:
                if connectedTile in oldFogPredictionArmies:
                    reusableOldFogTiles.append(connectedTile)
            while reusableQueue:
                currentTile = reusableQueue.popleft()
                for adjacent in currentTile.movable:
                    if adjacent in reusableSeen or adjacent not in oldFogPredictionArmies:
                        continue
                    reusableSeen.add(adjacent)
                    reusableOldFogTiles.append(adjacent)
                    reusableQueue.append(adjacent)

        reusableOldFogTileSet = set(reusableOldFogTiles)
        mandatoryKeep: typing.List[Tile] = []
        optionalOldKeep: typing.Set[Tile] = set()

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flow_fog_land_out_from_predicted_general_location:
        # only the tile a fresh tracked fog army currently occupies is mandatory land. Expected-path
        # and stale tracker tiles are still just predictions: they may be reused when contiguous with
        # the new connector, but they must not pin disconnected remnants around a moved general pick.
        freshTrackedArmyTiles: typing.Set[Tile] = set()
        for tile in existingPlayerTiles:
            army = self.armies.get(tile)
            if (army is not None
                    and army.player == player
                    and not army.scrapped
                    and not tile.visible
                    and not tile.discovered
                    and self.map.turn - army.last_seen_turn <= 10):
                freshTrackedArmyTiles.add(tile)

        for tile in existingPlayerTiles:
            if tile.isTempFogPrediction and not tile.discovered and tile not in freshTrackedArmyTiles and not tile.isGeneral:
                if tile in reusableOldFogTileSet:
                    optionalOldKeep.add(tile)
            else:
                mandatoryKeep.append(tile)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # old remnants are useful only while the scoreboard tile quota has room for them. BFS order
        # keeps the remnants closest to the new connector first; anything farther out becomes part of
        # the unused-value pool instead of fragmenting the new hypothesis.
        requiredNewConnectedTiles = {
            tile for tile in connectedTiles
            if tile.player != player and tile not in mandatoryKeep}
        reusableCapacity = max(
            0,
            self.map.players[player].tileCount - len(mandatoryKeep) - len(requiredNewConnectedTiles))
        retainedOldPredictions: typing.Set[Tile] = set()
        for tile in reusableOldFogTiles:
            if len(retainedOldPredictions) >= reusableCapacity:
                break
            if tile in optionalOldKeep:
                retainedOldPredictions.add(tile)

        keep = []
        for tile in existingPlayerTiles:
            if tile in mandatoryKeep or tile in retainedOldPredictions:
                keep.append(tile)
                if not tile.visible:
                    amt = playerExpectedFogTileCounts.get(tile.army, 0)
                    if amt > 0:
                        # reduce the expected fog counts by any tiles that we're keeping.
                        playerExpectedFogTileCounts[tile.army] = amt - 1
            elif tile.isTempFogPrediction and not tile.discovered and not tile.isGeneral:
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
                # wiping a speculative fog city must also remove the city-list membership created when
                # that hypothesis was converted. Otherwise the tile becomes an obstacle again while its
                # stale city entry still suppresses missing-city placement on the next rebuild.
                while tile in playerObj.cities:
                    playerObj.cities.remove(tile)
                self.map.reset_wrong_undiscovered_fog_guess(tile)
            else:
                keep.append(tile)

        keptOldPredictionTiles = set(keep).intersection(oldFogPredictionArmies.keys())
        unusedOldFogArmyValuesByTile = {
            tile: armyValue
            for tile, armyValue in oldFogPredictionArmies.items()
            if tile not in keptOldPredictionTiles}
        unusedOldFogArmyValues = list(unusedOldFogArmyValuesByTile.values())
        unusedOldFogArmyValues.sort(reverse=True)

        self.map.players[player].tiles = keep

        tilesToConvertToTempPlayer = set()

        numTilesToFillIn = self.map.players[player].tileCount - len(self.map.players[player].tiles)

        connectedDark = [t for t in connectedTiles if not t.visible or SearchUtils.any_where(t.movable, lambda m: not m.visible)]

        numStartTilesToFill = min(numTilesToFillIn, 24) - len(connectedDark)

        with self.perf_timer.begin_move_event(f'ArmyTracker fill land p{player}'):
            tempPredictions = self._fill_land_from_connected_tiles_for_player(player, bannedTiles, connectedDark, connectedTiles, numStartTilesToFill, numTilesToFillIn, ourGen, pathToUnelim, playerExpectedFogTileCounts, tilesToConvertToTempPlayer, genDistMap=genDistMap, maxGenReach=maxGenReach, reusedFogTileValues=unusedOldFogArmyValues, reusedFogTileValuesByTile=unusedOldFogArmyValuesByTile, generalAnchorTile=predictedGeneralLocation if predictedGeneralLocation in connectedTiles else None)

        self.map.players[player].tiles.extend(tempPredictions)

    def get_fog_connected_based_on_emergences(
            self,
            player: int,
            predictedGeneralLocation,
            additionalRequiredTiles: typing.Iterable[Tile] | None = None
    ) -> typing.Tuple[MapMatrixSet, TileSet, TileSet, Path | None, MapMatrixInterface[int] | None, int | None]:
        """
        Returns bannedTiles, connectedSet, coreConnectedSet, pathToClosestUneliminatedGenPosition,
        genDistMap (BFS distance from valid general positions through non-banned tiles), and
        maxGenReach (the farthest plausible land distance from a valid general position).
        @param player:
        @param predictedGeneralLocation:
        @param additionalRequiredTiles:
        @return:
        """
        tilesEverOwned = self.tiles_ever_owned_by_player[player]
        uneliminated = self.uneliminated_emergence_events[player]
        unrecapturedEmergenceEvents: typing.Set[Tile] = self.unrecaptured_emergence_events[player]
        validGenSpots = self.valid_general_positions_by_player[player]
        teamStats = self.map.get_team_stats(player)
        perfectInfo = teamStats.cityCount == len(teamStats.teamPlayers)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals:
        # in original FFA every player's fog land must anchor to THEIR OWN jointly
        # placed predicted general (ArmyTracker.ffa_general_placement), never to the
        # bot's target-player prediction that used to be passed for everyone. The
        # seed goes FIRST in requiredTiles so the spanning tree keeps it, and the
        # genDistMap flood originates at that seed so speculative fill grows from
        # the player's own spawn instead of the nearest of ALL valid candidates.
        isOriginalFfa = FfaGeneralPlacement.is_original_ffa(self.map)
        ffaSeed: Tile | None = None
        if isOriginalFfa:
            placement = self.ffa_general_placement
            if player < len(placement.positions):
                ffaSeed = placement.positions[player]
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals
            # and UnitTests/test_FfaGeneralPlacement.py::FfaGeneralPlacementTests.test_stale_ffa_seed_never_seeds_fog_land:
            # the cached joint seed can be disproved between placement.refresh and
            # this build (neutral-discovered, eliminated from the hard matrix), so
            # re-validate it against the CURRENT hard mask plus terrain/discovered
            # flags before it becomes a required tile or the genDistMap BFS source.
            # A known living general is the exception: it is authoritative even
            # when absent from the candidate matrix. No substitute anchor is
            # invented - an invalid seed simply falls back to the legacy evidence
            # path until the next placement.refresh picks a legal one.
            if ffaSeed is not None:
                if self.map.generals[player] is ffaSeed:
                    pass
                elif not (
                        validGenSpots[ffaSeed]
                        and not ffaSeed.discovered
                        and not ffaSeed.discoveredAsNeutral
                        and not ffaSeed.isMountain
                        and not ffaSeed.isNotPathable
                        and not ffaSeed.isCity):
                    ffaSeed = None

        bannedTiles = MapMatrixSet(self.map)
        for tile in self.map.get_all_tiles():
            if (tile.discoveredAsNeutral or tile.visible) and tile not in uneliminated and tile not in unrecapturedEmergenceEvents and tile not in tilesEverOwned:
                bannedTiles.add(tile)
                # logbook.info(f'BANNING {tile} because if (tile.discoveredAsNeutral {tile.discoveredAsNeutral} or tile.visible {tile.visible}) and tile not in uneliminated {tile not in uneliminated} and tile not in unrecapturedEmergenceEvents {tile not in unrecapturedEmergenceEvents} and tile not in tilesEverOwned {tile not in tilesEverOwned}')
            elif tile.isObstacle and perfectInfo:
                bannedTiles.add(tile)
                # logbook.info(f'BANNING {tile} because obstacle and perfectInfo')

        requiredTiles = []
        requiredIncluded = set()
        # The player's own FFA placement seed is the FIRST required tile: it is the
        # anchor the whole fog-land blob grows from (regression:
        # test_should_separate_ffa_fog_land_from_predicted_generals).
        if ffaSeed is not None:
            requiredIncluded.add(ffaSeed)
            requiredTiles.append(ffaSeed)
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # evidence sets are hash-ordered. Sorting terminals keeps root/tie selection stable across
        # Python processes when several minimum-length connectors are otherwise equally good.
        for tile in sorted(uneliminated.keys(), key=lambda t: t.tile_index):
            # if not SearchUtils.any_where(tile.movable, lambda t: not t.visible):
            #     continue
            if tile not in requiredIncluded:
                requiredIncluded.add(tile)
                requiredTiles.append(tile)

        for tile in sorted(unrecapturedEmergenceEvents, key=lambda t: t.tile_index):
            if tile not in requiredIncluded:
                requiredIncluded.add(tile)
                requiredTiles.append(tile)

        if additionalRequiredTiles is not None:
            for t in additionalRequiredTiles:
                if t not in requiredIncluded:
                    requiredIncluded.add(t)
                    requiredTiles.append(t)

        if isOriginalFfa:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals
            # and UnitTests/test_FfaGeneralPlacement.py::FfaGeneralPlacementTests.test_ffa_fog_connects_observed_land_evidence_without_emergence:
            # the seed alone must not satisfy requiredIncluded - genuine observed
            # land (positive-weight, non-transferred GeneralLandEvidence) still
            # anchors the spanning web so historical known land is not lost just
            # because a seed exists. Raw tilesEverOwned is deliberately NOT used
            # here for FFA: it can be contaminated by temp-fog inference, while
            # the evidence dict only contains actual observations.
            for evidence in sorted(self.ffa_general_land_evidence[player].values(), key=lambda e: e.tile.tile_index):
                evidenceTile = evidence.tile
                if evidence.weight() <= 0.0 or evidenceTile in requiredIncluded:
                    continue
                requiredIncluded.add(evidenceTile)
                requiredTiles.append(evidenceTile)

        # I think this is messing stuff up
        if len(requiredIncluded) == 0:
            for tile in sorted(tilesEverOwned, key=lambda t: t.tile_index):
                if tile.isNotPathable:
                    continue
                if isOriginalFfa and tile.isTempFogPrediction:
                    continue
                if not SearchUtils.any_where(tile.movable, lambda t: not t.visible):
                    continue
                requiredIncluded.add(tile)
                requiredTiles.append(tile)

        # # find the closest un-eliminated valid general location:
        # pathToUnelim = SearchUtils.breadth_first_find_queue(self.map, requiredTiles, lambda t, _1, _2: validGenSpots[t], noNeutralCities=True)
        # if pathToUnelim is not None and pathToUnelim.tail.tile not in requiredIncluded:
        #     requiredIncluded.add(pathToUnelim.tail.tile)
        #     requiredTiles.append(pathToUnelim.tail.tile)
        # if len(requiredTiles) == 0:
        #     logbook.warning(f'ArmyTracker found no tiles to build fog land from for player {player}')
        #     return

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_prune_dead_fog_land_prediction_on_empty_discovery:
        # the predicted location can be freshly disproved (sighted neutral this turn) while the
        # bot-level refresh in perform_move_prep runs after this builder; a stale anchor drags the
        # spanning tree toward proven-empty land, so only anchor to a still-valid candidate.
        stalePredictedGen = predictedGeneralLocation is not None and not validGenSpots[predictedGeneralLocation]
        if stalePredictedGen:
            predictedGeneralLocation = None

        validGenSpotTiles = [t for t in validGenSpots]
        genDistMap: MapMatrixInterface[int] | None = None
        if ffaSeed is not None:
            # BFS distance from the player's OWN seed through non-banned tiles, so
            # fill ordering originates at the chosen spawn rather than the nearest
            # of every remaining valid general candidate.
            genDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, [ffaSeed], skipTiles=bannedTiles)
        elif predictedGeneralLocation is not None and predictedGeneralLocation not in bannedTiles:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flow_fog_land_out_from_predicted_general_location:
            # with a live predicted location the speculative fog land must flow OUT from
            # that pick, not from every still-legal spawn. Sourcing the flood at all
            # validGenSpotTiles made every remaining candidate a dist-0 source, so
            # maxGenReach (the dist covering tileCount tiles) collapsed to 0 whenever
            # candidates outnumbered tileCount (42 spawns vs 39 tiles at 1v_B408Lz t74)
            # and the fill could only convert the candidates themselves - 39 scattered
            # single-tile 'enemy land' marks on nearly every spawn candidate instead of
            # one contiguous blob grown from (13,10).
            genDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, [predictedGeneralLocation], skipTiles=bannedTiles)
        elif len(validGenSpotTiles) > 0:
            genDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, validGenSpotTiles, skipTiles=bannedTiles)

        with self.perf_timer.begin_move_event(f'Fog land build get_spanning_tree_set_from_tile_lists p{player} (num required {len(requiredTiles)})'):
            connectedSet, missingRequired = MapSpanningUtils.get_spanning_tree_set_from_tile_lists(self.map, requiredTiles, bannedTiles, deterministicTileOrder=True, minimizeSmallTerminalTrees=True)
            # connectedTiles = [t for t in connectedSet]
            self.unconnectable_tiles[player] = missingRequired
            coreConnected = MapSpanningUtils.trim_spanning_tree_ends_as_new_set(toTrim=connectedSet, trimDepth=5, minRemainingCount=int(0.49 + len(connectedSet) / 3))
        # with self.perf_timer.begin_move_event(f'ArmyTracker build_network_x_steiner_tree p{player} (num banned {len(bannedTileList)}, required {len(requiredTiles)})'):
        #     connectedTiles = GatherSteiner.build_network_x_steiner_tree(self.map, requiredTiles, bannedTiles=bannedTiles)
        self.player_connected_tiles[player] = connectedSet

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # a general candidate must be able to explain every piece of hard emergence evidence within
        # the player's scoreboard tile count. Simply attaching each candidate to the evidence-only
        # connector is not a sound feasibility test (a different shared backbone can be several tiles
        # shorter), so evaluate the small joint connector for each still-valid candidate. This runs
        # only on full evidence rebuilds, not on the per-turn incremental fill path. If every
        # candidate fails, the evidence itself is inconsistent, so leave the matrix unchanged rather
        # than cascading an over-elimination.
        if not isOriginalFfa and len(connectedSet) > 0 and len(missingRequired) == 0:
            playerTileCount = self.map.players[player].tileCount
            if playerTileCount > 0:
                genPositionTiles = self.map.valid_spawns if self.map.valid_spawns else self.map.pathable_tiles
                feasibleGenPositions: typing.Set[Tile] = set()
                with self.perf_timer.begin_move_event(f'Fog land build validate general connector capacity p{player}'):
                    for genPosition in genPositionTiles:
                        if not validGenSpots.raw[genPosition.tile_index]:
                            continue
                        requiredWithCandidate = list(requiredTiles)
                        if genPosition not in requiredWithCandidate:
                            requiredWithCandidate.append(genPosition)
                        candidateConnected, candidateMissing = MapSpanningUtils.get_spanning_tree_set_from_tile_lists(
                            self.map,
                            requiredWithCandidate,
                            set(bannedTiles),
                            deterministicTileOrder=True,
                            minimizeSmallTerminalTrees=True,
                            allowUndiscoveredObstacles=True)
                        if len(candidateMissing) == 0 and len(candidateConnected) <= playerTileCount:
                            feasibleGenPositions.add(genPosition)

                if len(feasibleGenPositions) > 0:
                    eliminatedAnyByConnectorCapacity = False
                    for genPosition in genPositionTiles:
                        if validGenSpots.raw[genPosition.tile_index] and genPosition not in feasibleGenPositions:
                            validGenSpots.raw[genPosition.tile_index] = False
                            eliminatedAnyByConnectorCapacity = True

                    if eliminatedAnyByConnectorCapacity:
                        validGenSpotTiles = [t for t in validGenSpots]
                        if predictedGeneralLocation is not None and not validGenSpots[predictedGeneralLocation]:
                            predictedGeneralLocation = None
                            stalePredictedGen = True
                        if predictedGeneralLocation is not None and predictedGeneralLocation not in bannedTiles:
                            genDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, [predictedGeneralLocation], skipTiles=bannedTiles)
                        elif len(validGenSpotTiles) > 0:
                            genDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, validGenSpotTiles, skipTiles=bannedTiles)
                        else:
                            genDistMap = None

        # TODO this was just bad, why did I add it?
        # if self.map.players[player].cityCount == 1:
        #     with self.perf_timer.begin_move_event(f'Fog land build add_emergence_around_minimum_connected_tree p{player}'):
        #         self.add_emergence_around_minimum_connected_tree(connectedTiles, requiredTiles, player)
        with self.perf_timer.begin_move_event(f'Fog land build connecting to valid gen spawn p{player}'):
            pathToUnelim: Path | None = None
            if predictedGeneralLocation is not None:
                if predictedGeneralLocation not in connectedSet:
                    predictedPath = SearchUtils.breadth_first_find_queue(
                        self.map,
                        [predictedGeneralLocation],
                        lambda t, _1, _2: t in connectedSet,
                        noNeutralCities=True,
                        skipTiles=bannedTiles,
                        noLog=True)  # , prioFunc=lambda t: (ourGen.x - t.x)**2 + (ourGen.y - t.y)**2
                    if predictedPath is not None:
                        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
                        # a spawn hypothesis whose minimum connector already needs more land than the
                        # player owns cannot explain all required emergence evidence. Do not anchor the
                        # rebuild to that impossible prediction and then tear the connector back apart
                        # during over-tile cleanup; fall through to the closest spawn that can fit.
                        projectedConnectedCount = len(connectedSet) + sum(
                            1 for pathTile in predictedPath.tileList if pathTile not in connectedSet)
                        if projectedConnectedCount <= self.map.players[player].tileCount:
                            pathToUnelim = predictedPath

                # find the closest un-eliminated valid general location:
                if pathToUnelim is None and predictedGeneralLocation not in connectedSet:
                    pathToUnelim = SearchUtils.breadth_first_find_queue(
                        self.map,
                        [t for t in validGenSpots],
                        lambda t, _1, _2: t in connectedSet,
                        noNeutralCities=True,
                        skipTiles=bannedTiles,
                        noLog=True)  # , prioFunc=lambda t: (ourGen.x - t.x)**2 + (ourGen.y - t.y)**2
            elif stalePredictedGen:
                # the prediction was just disproved: still anchor the connected set to the nearest
                # remaining valid spawn so the fill regrows from real candidates
                pathToUnelim = SearchUtils.breadth_first_find_queue(
                    self.map,
                    [t for t in validGenSpots],
                    lambda t, _1, _2: t in connectedSet,
                    noNeutralCities=True,
                    skipTiles=bannedTiles,
                    noLog=True)  # , prioFunc=lambda t: (ourGen.x - t.x)**2 + (ourGen.y - t.y)**2

            rebuiltWithGeneralAnchor = False
            if pathToUnelim is not None:
                pathToUnelim = pathToUnelim.get_reversed()
                generalAnchorTile = pathToUnelim.tail.tile
            elif predictedGeneralLocation is not None and predictedGeneralLocation in connectedSet:
                generalAnchorTile = predictedGeneralLocation
            else:
                generalAnchorTile = None

            if generalAnchorTile is not None and generalAnchorTile not in requiredIncluded:
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
                # the general hypothesis is one of the nodes the fog land must connect, not an
                # afterthought stapled onto an emergence-only tree. Rebuilding the Steiner set with
                # the spawn included lets shared connector tiles do double duty (for example the
                # 10,8 corridor) instead of producing a shorter emergence-only branch plus a long
                # separate tail to the spawn.
                requiredWithGeneral = list(requiredTiles)
                requiredWithGeneral.append(generalAnchorTile)
                connectedSet, missingRequired = MapSpanningUtils.get_spanning_tree_set_from_tile_lists(
                    self.map,
                    requiredWithGeneral,
                    bannedTiles,
                    deterministicTileOrder=True,
                    minimizeSmallTerminalTrees=True)
                self.unconnectable_tiles[player] = missingRequired
                rebuiltWithGeneralAnchor = True

            if pathToUnelim is not None:
                if not rebuiltWithGeneralAnchor:
                    for tile in pathToUnelim.tileList:
                        if tile not in connectedSet:
                            connectedSet.add(tile)
                # TODO stop logging bannedTiles super expensive
                logbook.info(f'found pathToUnelim {pathToUnelim}, resulting in {len(connectedSet)} connectedSet tiles') #and bannedTiles ({bannedTiles})')
            else:
                logbook.warning(f'no pathToUnelim to p{player} spawn found!?')

            self.player_connected_tiles[player] = connectedSet

        if (rebuiltWithGeneralAnchor
                and generalAnchorTile is not None
                and generalAnchorTile is not predictedGeneralLocation
                and generalAnchorTile not in bannedTiles):
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
            # when the requested prediction is impossible and the connector falls back to a feasible
            # spawn, fill ordering and the reach bound must radiate from the spawn actually anchoring
            # the land, not from the rejected hypothesis.
            genDistMap = SearchUtils.build_distance_map_matrix_with_skip(self.map, [generalAnchorTile], skipTiles=bannedTiles)

        self._connect_discovered_enemy_land_connector_tiles(player, connectedSet, bannedTiles)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_prune_dead_fog_land_prediction_on_empty_discovery:
        # the player's land must be contiguous with SOME remaining general spawn and totals
        # tileCount tiles, so the farthest it could possibly reach is the distance at which a flood
        # from the valid spawns covers tileCount non-banned tiles. Predictions beyond that are
        # provably dead land disconnected from every remaining general position (in N92iSpgIx t142,
        # (4,13)/(5,13) sighted empty shrank valid spots to the (3,3)/(3,11) clusters, leaving
        # (0,16),(0,17),(6,17),(7,16),(9,16),(9,17),(10,16) all past the bound). Required
        # emergence anchors always extend the bound: 'was really there' evidence outranks distance.
        maxGenReach: int | None = None
        if genDistMap is not None:
            plausibleDists = []
            for tile in self.map.get_all_tiles():
                dist = genDistMap.raw[tile.tile_index]
                if dist >= 1000 or tile.isObstacle or tile in bannedTiles:
                    continue
                plausibleDists.append(dist)
            plausibleDists.sort()
            if len(plausibleDists) > 0:
                maxGenReach = plausibleDists[min(self.map.players[player].tileCount, len(plausibleDists)) - 1]
            else:
                maxGenReach = 0
            for tile in requiredTiles:
                tileGenDist = genDistMap.raw[tile.tile_index]
                if tileGenDist < 1000:
                    maxGenReach = max(maxGenReach, tileGenDist)
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
            # only leaf-trim the spanning set — dropping a CONNECTOR tile between required
            # emergence anchors would sever land the set exists to connect. Iterated
            # leaf-trim still eats entire dead-end branches beyond the reach bound
            # (test_should_prune_dead_fog_land_prediction_on_empty_discovery).
            requiredSet = set(requiredTiles)
            prunedTiles: typing.List[Tile] = []
            while True:
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
                # connectedSet is hash-ordered; choose the canonical lowest-index leaf so iterative
                # reach pruning cannot produce process-dependent connector tails.
                leaf = next(
                    iter(sorted(
                        (t for t in connectedSet
                         if t not in requiredSet
                         and genDistMap.raw[t.tile_index] > maxGenReach
                         and sum(1 for a in t.adjacents if a in connectedSet) <= 1),
                        key=lambda t: t.tile_index)),
                    None)
                if leaf is None:
                    break
                connectedSet.remove(leaf)
                prunedTiles.append(leaf)
            logbook.info(f'FOG GEN REACH p{player} turn={self.map.turn} maxGenReach={maxGenReach} plausibleTiles={len(plausibleDists)} prunedConn={len(connectedSet)} validGens={len(validGenSpotTiles)} pruned={prunedTiles}')

        coreConnected = MapSpanningUtils.trim_spanning_tree_ends_as_new_set(toTrim=connectedSet, trimDepth=5, minRemainingCount=int(0.49 + len(connectedSet) / 3))

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals:
        # the FFA seed must remain a fill origin even when the spanning-tree end-trim
        # would have shaved it off as a leaf.
        if ffaSeed is not None and ffaSeed in connectedSet:
            coreConnected.add(ffaSeed)

        return bannedTiles, connectedSet, coreConnected, pathToUnelim, genDistMap, maxGenReach

    def _connect_discovered_enemy_land_connector_tiles(
            self,
            player: int,
            connectedSet: typing.Set[Tile],
            bannedTiles: TileSet
    ) -> None:
        """Connect persistent enemy-land connector evidence into the fog connected set."""
        for tile in sorted(self.discovered_enemy_land_connector_tiles[player], key=lambda t: t.tile_index):
            if tile.player != player or not SearchUtils.any_where(tile.movable, lambda t: not t.visible):
                self.discovered_enemy_land_connector_tiles[player].discard(tile)
                continue
            if tile in connectedSet or len(connectedSet) == 0:
                continue

            pathToConnectedLand = SearchUtils.breadth_first_find_queue(
                self.map,
                [tile],
                lambda t, _1, _2: t in connectedSet,
                noNeutralCities=True,
                skipTiles=bannedTiles,
                noLog=True)
            if pathToConnectedLand is None:
                continue

            for pathTile in pathToConnectedLand.tileList:
                if pathTile not in connectedSet:
                    connectedSet.add(pathTile)

    def _build_fog_city_expansion_capacity_by_tile(
            self,
            componentData: FillableComponentData
    ) -> typing.Dict[Tile, int]:
        """
        Build the contiguous unseen-land capacity each potential fog city would join or connect.
        The capacity is one (the city tile itself) plus the sizes of the distinct fillable
        components cardinally adjacent to the obstacle/city.

        @param componentData: Shared fillable-component labels for the current fog-knowledge state.
        @return: Potential fog city tile -> capacity of the contiguous landmass it can belong to.
        """
        expansionCapacityByTile: typing.Dict[Tile, int] = {}
        for tile in self.map.get_all_tiles():
            if not tile.isUndiscoveredObstacle and not (tile.isCity and tile.isNeutral):
                continue
            componentIds: typing.Set[int] = set()
            for adjacent in tile.movable:
                componentId = componentData.component_id_by_tile.get(adjacent)
                if componentId is not None:
                    componentIds.add(componentId)
            expansionCapacityByTile[tile] = 1 + sum(
                componentData.size_by_component_id[componentId]
                for componentId in componentIds)
        return expansionCapacityByTile

    def _fill_land_from_connected_tiles_for_player(
            self,
            player: int,
            bannedTiles,
            connectedDark,
            connectedTiles,
            numStartTilesToFill,
            numTilesToFillIn,
            ourGen,
            pathToPotentialEnGeneral,
            playerExpectedFogTileCounts,
            outputTilesToBeConverted,
            genDistMap: MapMatrixInterface[int] | None = None,
            maxGenReach: int | None = None,
            reusedFogTileValues: typing.Iterable[int] | None = None,
            reusedFogTileValuesByTile: typing.Dict[Tile, int] | None = None,
            generalAnchorTile: Tile | None = None
    ) -> typing.List[Tile]:
        """
        Returns temp prediction tiles

        @param bannedTiles:
        @param connectedDark: ConnectedTiles that are not visible or have a not visible movable, and are part of the required connection plan (?)
        @param connectedTiles: The spanning tree built from connection points (emergences and discoveries).
        @param numStartTilesToFill: Num tiles near enemy general (pathToUnelim tail) to fill in specifically, since the tiles shouldn't actually be evenly distributed near our land
        @param numTilesToFillIn: Num tiles to fill in in total
        @param ourGen:
        @param pathToPotentialEnGeneral:
        @param playerExpectedFogTileCounts: The expected number of tiles of each tile value the opponent should have in the fog, per the opponentTracker fog tracker.
        @param outputTilesToBeConverted:
        @param genDistMap: BFS distance from each tile to the fog-land anchor (the player's
            FFA seed, else the predicted general location, else the nearest valid general
            position) through non-banned tiles; None disables the reach bound.
        @param maxGenReach: Farthest distance from that anchor a tile may be converted at;
            tiles beyond it stay traversable but are never predicted (they cannot belong to
            a land blob of tileCount tiles grown out of the anchor).
        @param reusedFogTileValues: Army values from dropped old predictions, available for new filler tiles.
        @param reusedFogTileValuesByTile: Dropped old prediction army values keyed by their original tile;
            a tile reselected by the new connected blob must recover its own prior value before the
            anonymous value pool is used.
        @param generalAnchorTile: General-position anchor to use when the connector already contains
            that anchor and therefore no separate pathToPotentialEnGeneral exists.
        @return:
        """
        # Tests/test_FogLandBuilder.py test_should_prune_dead_fog_land_prediction_on_empty_discovery:
        # tiles disproved by neutral-discovery floods (drop_incorrect_player_fog_around) may still be
        # pathed THROUGH for connectivity, but must never be converted back into this player's temp
        # predictions. This is deliberately NOT a bannedTiles union: banning them from the spanning
        # tree / fill BFS corrupts emergence accumulation and expansion pathing
        # (test_should_not_over_emerge_fog_island_dips / test_should_track_army_into_the_fog).
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # fog-disproved tiles are soft voronoi inference, not hard neutral sightings. When the
        # current multi-emergence connector explicitly needs one of those hidden tiles, the newer
        # connectivity evidence outranks the older inference; otherwise the required connector is
        # built on paper but silently never materialized.
        nonConvertibleTiles = set(self._get_active_fog_disproved_tiles(player)).difference(connectedTiles)
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_shouldnt_over_build_fog_land_on_vision_loss__when_enemy_out_of_cave_tiles_but_has_wallbreak_city:
        # a tile sighted neutral during the CURRENT turn's update (darkened with lastSeen ==
        # map.turn - 1) provably cannot have been captured since - the enemy's only intervening
        # move was visible elsewhere ((17,16)/(16,17) at oNee0ECyL t207, enemy visibly moved
        # 16,15->16,16). Fresh neutral sightings outrank stale tilesEverOwned evidence, so they
        # join the non-convertible set. Copied union - must not pollute the live per-player
        # disproved set, which would over-block the tile in later turns once it is genuinely
        # unknown again.
        for tile in self.map.get_all_tiles():
            if tile.discoveredAsNeutral and tile.lastSeen >= self.map.turn - 1:
                nonConvertibleTiles.add(tile)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_separate_ffa_fog_land_from_predicted_generals:
        # in original FFA each player's speculative fog fill must stay on their own
        # side of the map: a tile strictly closer (Manhattan) to ANOTHER living
        # player's jointly placed seed than to this player's own seed is somebody
        # else's probable land and must never be converted into this player's temp
        # prediction. Hard evidence always outranks the Voronoi guess: emergence
        # events, unrecaptured emergences, tiles ever owned, and discovered enemy
        # land connector tiles stay convertible, and every other player's exact
        # seed tile is unconditionally non-convertible (it is THEIR general, never
        # our speculative land). No spawn-distance radius is imposed on land -
        # only the generals themselves are spaced.
        if FfaGeneralPlacement.is_original_ffa(self.map):
            placement = self.ffa_general_placement
            ownSeed = placement.positions[player] if player < len(placement.positions) else None
            otherSeeds: typing.List[Tile] = []
            for otherPlayer in range(len(self.map.players)):
                if otherPlayer == player or self.map.players[otherPlayer].dead:
                    continue
                if otherPlayer < len(placement.positions):
                    otherSeed = placement.positions[otherPlayer]
                    if otherSeed is not None:
                        otherSeeds.append(otherSeed)
            hardEvidenceTiles = (
                set(self.uneliminated_emergence_events[player].keys())
                | set(self.unrecaptured_emergence_events[player])
                | set(self.tiles_ever_owned_by_player[player])
                | set(self.discovered_enemy_land_connector_tiles[player]))
            nonConvertibleTiles.update(otherSeeds)
            if ownSeed is not None and len(otherSeeds) > 0:
                for tile in self.map.get_all_tiles():
                    # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
                    # the connector is the hypothesis being materialized, not discretionary Voronoi
                    # filler. When emergence evidence requires a corridor through the wall-break city,
                    # every hidden connector tile must be convertible even if the coarse FFA seed
                    # partition guesses that another player is nearer; otherwise the tree exists in
                    # connectedTiles but remains a chain of neutral holes on the actual map.
                    if tile in nonConvertibleTiles or tile in hardEvidenceTiles or tile in connectedTiles:
                        continue
                    ownDistance = self.map.manhattan_dist(tile, ownSeed)
                    for otherSeed in otherSeeds:
                        if self.map.manhattan_dist(tile, otherSeed) < ownDistance:
                            nonConvertibleTiles.add(tile)
                            break

        numInteriorFogCitiesToReserve = 0
        wallExpansionCapacityByTile: typing.Dict[Tile, int] = {}
        secondIterConnected = connectedTiles.copy()
        if pathToPotentialEnGeneral is not None:
            secondIterConnected.update(pathToPotentialEnGeneral.tileList)
        approxEnGen = pathToPotentialEnGeneral.tail.tile if pathToPotentialEnGeneral is not None else generalAnchorTile
        if approxEnGen is not None:
            # this ban makes it so we don't try to double-fill the connectedDark tiles. These can be pathed through but wont be converted.
            nearGenBan = bannedTiles.copy()
            for t in connectedDark:
                nearGenBan.add(t)

            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
            # when the predicted general itself is the sole connector seed there is no pathToUnelim
            # object, but the wall-break city analysis still needs that seed as its anchor. Otherwise
            # a exactly-seeded prediction skipped missing-city conversion entirely and could never
            # flood through the wall into the large bottom-left component.
            numMissingCities = self.get_team_missing_city_count_by_player(player)
            fillableComponentData = self.ffa_general_placement.label_fillable_component_data(self.map, treat_unconfirmed_fog_cities_as_walls=True)
            wallExpansionCapacityByTile = self._build_fog_city_expansion_capacity_by_tile(fillableComponentData)
            anchorFillCapacity = fillableComponentData.capacity_by_tile.get(approxEnGen, 0)
            wallExpansionNeeded = anchorFillCapacity < self.map.players[player].tileCount
            wallBreakCandidateTiles: typing.Set[Tile] | None = None
            if wallExpansionNeeded:
                anchorComponentId = fillableComponentData.component_id_by_tile.get(approxEnGen)
                if anchorComponentId is not None:
                    wallBreakCandidateTiles = set()
                    for potentialCity, expansionCapacity in wallExpansionCapacityByTile.items():
                        if expansionCapacity < self.map.players[player].tileCount:
                            continue
                        adjacentComponentIds: typing.Set[int] = set()
                        for adjacent in potentialCity.movable:
                            adjacentComponentId = fillableComponentData.component_id_by_tile.get(adjacent)
                            if adjacentComponentId is not None:
                                adjacentComponentIds.add(adjacentComponentId)
                        if anchorComponentId in adjacentComponentIds:
                            wallBreakCandidateTiles.add(potentialCity)
                    if len(wallBreakCandidateTiles) == 0:
                        wallBreakCandidateTiles = None
            # < 30 because if they have basically ALL the cities then we'll just flood-fill their cities with the land-filler, instead..
            while 0 < numMissingCities < 20:
                cutoffDist = max(1, min(10, numStartTilesToFill - len(outputTilesToBeConverted) - numMissingCities))
                if wallExpansionNeeded:
                    # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
                    # numStartTilesToFill is a land-fill budget, not evidence about where the missing
                    # cities are. When the evidence anchor's obstacle-bounded pocket cannot hold the
                    # player's scoreboard tile count (22 fillable tiles vs 107 agds tiles), at least
                    # one missing city must be a wall break outside that pocket; collapsing the city
                    # search radius to 1 just because the raw land fill is already over budget makes
                    # the builder pick whatever obstacle happens to be adjacent (2,7) instead of the
                    # real bottom-left wall-break city.
                    cutoffDist = max(cutoffDist, 10)
                logbook.info(f"_fill_land_from_connected_tiles_for_player FINDING NEXT FOG CITY FOR PLAYER {player} for not-fog-city tile {str(approxEnGen)} (dist {cutoffDist}, missing remaining {numMissingCities})")
                potCity = self.find_next_fog_city_candidate_near_tile(player, approxEnGen, cutoffDist=cutoffDist, distanceWeightReduction=5, wallBreakWeight=4, emergenceWeight=1.0, wallExpansionCapacityByTile=wallExpansionCapacityByTile, requiredCandidateTiles=wallBreakCandidateTiles)
                if potCity is None:
                    break
                numMissingCities -= 1
                outputTilesToBeConverted.add(potCity)
                logbook.info(f'setting fog city {potCity} to be player owned in _fill_land_from_connected_tiles_for_player. Connecting it.')
                self.determine_tiles_to_fill_in(outputTilesToBeConverted, nearGenBan, outputTilesToBeConverted, numStartTilesToFill + 1, nonConvertibleTiles=nonConvertibleTiles, genDistMap=genDistMap, maxGenReach=maxGenReach)  # +1 because the final tile is already part of our connected set
                if wallBreakCandidateTiles is not None and genDistMap is not None:
                    # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
                    # one proven wall-break gate is enough to explain how the enemy reached the large
                    # component. The remaining missing cities are not additional gates; they are
                    # distributed inside the flooded landmass after the fill below, so the picker does
                    # not convert an implausible contiguous chain of wall obstacles.
                    numInteriorFogCitiesToReserve = numMissingCities
                    break

            if numInteriorFogCitiesToReserve == 0 and numMissingCities > 0 and numTilesToFillIn > numMissingCities:
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
                # missing cities are certainties, not optional decoration. When the scoreboard requires
                # a large hidden landmass, the unlocated cities must be embedded somewhere in that same
                # contiguous hypothesis; converting only the first obstacle beside the general leaves
                # real wall/city corridors treated as impassable mountains and the fill starves even
                # though sufficient land exists beyond them. Reserve the remaining missing-city count
                # here and place them inside the filled landmass below, where contiguity and adjacency
                # can identify plausible city locations.
                numInteriorFogCitiesToReserve = numMissingCities

            # here we make sure our connected tiles also connect to the enemy general
            if pathToPotentialEnGeneral is not None:
                nearGenBan.discard(pathToPotentialEnGeneral.tail.tile)
            self.determine_tiles_to_fill_in([approxEnGen], nearGenBan, outputTilesToBeConverted, numStartTilesToFill + 1, nonConvertibleTiles=nonConvertibleTiles, genDistMap=genDistMap, maxGenReach=maxGenReach)  # +1 because the final tile is already part of our connected set
            # we want to start our second whole expansiony thingy from these new tiles, too, because probably they've expanded backwards some.
            secondIterConnected = list(itertools.chain.from_iterable([connectedTiles, outputTilesToBeConverted]))

        finalFillTarget = max(len(outputTilesToBeConverted), numTilesToFillIn - numInteriorFogCitiesToReserve)
        self.determine_tiles_to_fill_in(secondIterConnected, bannedTiles, outputTilesToBeConverted, finalFillTarget, nonConvertibleTiles=nonConvertibleTiles, genDistMap=genDistMap, maxGenReach=maxGenReach)

        if numInteriorFogCitiesToReserve > 0:
            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left:
            # after the wall break, hidden cities should be the obstacles embedded in the contiguous
            # fill (most adjacent predicted-land sides, then closest to the landmass anchor). This is
            # the same contiguous-land hypothesis used for normal fill tiles; without it the builder
            # leaves interior obstacles neutral while painting farther, less plausible extremities.
            interiorFogCityCandidates: typing.List[typing.Tuple[Tile, int, int, int]] = []
            for potentialCity in self.map.get_all_tiles():
                if (not potentialCity.isUndiscoveredObstacle or potentialCity in outputTilesToBeConverted
                        or potentialCity in nonConvertibleTiles):
                    continue
                adjacentFillCount = 0
                for adjacent in potentialCity.movable:
                    if ((adjacent in outputTilesToBeConverted or adjacent.player == player)
                            and not adjacent.isObstacle):
                        adjacentFillCount += 1
                if adjacentFillCount == 0:
                    continue
                generalDist = genDistMap.raw[potentialCity.tile_index] if genDistMap is not None else 0
                if maxGenReach is not None and generalDist > maxGenReach:
                    continue
                interiorFogCityCandidates.append((
                    potentialCity,
                    adjacentFillCount,
                    generalDist,
                    wallExpansionCapacityByTile.get(potentialCity, 0)))
            interiorFogCityCandidates.sort(key=lambda candidate: (0 if candidate[1] >= 3 else 1, candidate[2], -candidate[1], -candidate[3], candidate[0].tile_index))

            for potentialCity, _, _, _ in interiorFogCityCandidates[:numInteriorFogCitiesToReserve]:
                outputTilesToBeConverted.add(potentialCity)
                self.convert_fog_city_to_player_owned(potentialCity, player)

        currentTileAmount = SearchUtils.Counter(1)
        if len(playerExpectedFogTileCounts) > 0:
            currentTileAmount.value = max(playerExpectedFogTileCounts.keys())
        if len(playerExpectedFogTileCounts) == 0:
            playerExpectedFogTileCounts[1] = 1
        tileAmountLeft = SearchUtils.Counter(playerExpectedFogTileCounts[currentTileAmount.value])
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # replacement fill consumes the army values from old predictions that the rebuild actually
        # dropped before falling back to the opponent-tracker distribution. This preserves the
        # existing tile-value hypothesis instead of repainting the new connector with generic filler.
        reusableFogValues = deque(reusedFogTileValues) if reusedFogTileValues is not None else deque()
        reusableFogValuesByTile = dict(reusedFogTileValuesByTile) if reusedFogTileValuesByTile is not None else {}
        tempPredictions = []
        overwriteArmyThresh = self.track_threshold // 2 + 1

        updateReachable = [False]
        convertingExactOldTiles = [True]
        convertedTiles: typing.Set[Tile] = set()

        def foreachConverterFunc(tile: Tile, dist: int):
            if tile.visible:
                return

            if tile.army > overwriteArmyThresh:
                return

            if tile.isGeneral or tile.isCostlyNeutralCity:
                return

            # Tests/test_FogLandBuilder.py test_should_prune_dead_fog_land_prediction_on_empty_discovery:
            # disproved tiles are never converted, but returning isObstacle still lets the BFS traverse
            # them so predictions beyond the disproved region remain reachable.
            if tile not in outputTilesToBeConverted or tile in nonConvertibleTiles or tile in convertedTiles:
                return tile.isObstacle

            # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flow_fog_land_out_from_predicted_general_location:
            # a reselected tile must recover the army value it had in the previous hypothesis before
            # ANY anonymous filler consumes that value. Convert exact old tiles in a first pass, then
            # use the remaining dropped-value pool for genuinely new tiles in the second pass.
            hasExactOldValue = tile in reusableFogValuesByTile
            if convertingExactOldTiles[0] != hasExactOldValue:
                return tile.isObstacle

            tile.isTempFogPrediction = True
            tempPredictions.append(tile)
            convertedTiles.add(tile)
            usedReusableValue = False
            if hasExactOldValue:
                tile.army = reusableFogValuesByTile.pop(tile)
                reusableFogValues.remove(tile.army)
                usedReusableValue = True
            elif len(reusableFogValues) > 0:
                tile.army = reusableFogValues.popleft()
                usedReusableValue = True

            if usedReusableValue:
                expectedAmount = playerExpectedFogTileCounts.get(tile.army, 0)
                if expectedAmount > 0:
                    playerExpectedFogTileCounts[tile.army] = expectedAmount - 1
                    if tile.army == currentTileAmount.value:
                        tileAmountLeft.value -= 1
            else:
                tile.army = currentTileAmount.value
                tileAmountLeft.value -= 1
            while tileAmountLeft.value <= 0 and currentTileAmount.value > 1:
                currentTileAmount.value -= 1
                tileAmountLeft.value = playerExpectedFogTileCounts.get(currentTileAmount.value, 0)

            tile.player = player
            if tile.isUndiscoveredObstacle or (tile.isCity and tile.player == -1):
                logbook.info(f'UPDATING REACHABLE BECAUSE OF {tile} IN _fill_land_from_connected_tiles_for_player')
                self.convert_fog_city_to_player_owned(tile, player)
                updateReachable[0] = True

        # aInFinal = self.map.GetTile(8, 12) in tempPredictions
        # bInFinal = self.map.GetTile(8, 11) in tempPredictions
        # aInToConvert = self.map.GetTile(8, 12) in tilesToConvertToTempPlayer
        # bInToConvert = self.map.GetTile(8, 11) in tilesToConvertToTempPlayer
        #
        # aInPath = self.map.GetTile(8, 12) in pathToUnelim.tileSet
        # bInPath = self.map.GetTile(8, 11) in pathToUnelim.tileSet
        #
        # aInConnectedDark = self.map.GetTile(8, 12) in connectedDark
        # bInConnectedDark = self.map.GetTile(8, 11) in connectedDark
        if len(reusableFogValuesByTile) > 0:
            SearchUtils.breadth_first_foreach_dist_fast_incl_neut_cities(self.map, self.map.players[self.map.player_index].tiles, maxDepth=250, foreachFunc=foreachConverterFunc)
        convertingExactOldTiles[0] = False
        SearchUtils.breadth_first_foreach_dist_fast_incl_neut_cities(self.map, self.map.players[self.map.player_index].tiles, maxDepth=250, foreachFunc=foreachConverterFunc)
        if updateReachable[0]:
            self.map.update_reachable()

        return tempPredictions

    def get_team_missing_city_count_by_player(self, player: int) -> int:
        """
        Gets the number of cities the players TEAM has that we have never had vision of yet (so basically the number of undiscovered obstacles that are cities).
        Excludes fog-guess cities.

        @param player:
        @return:
        """
        unkCount = 0
        for pIdx in self.map.get_teammates(player):
            p = self.map.players[pIdx]
            if p.dead:
                continue
            # general doesn't count
            unkCount += p.cityCount - 1 - len(p.cities)

        return max(0, unkCount)

    def _get_active_fog_disproved_tiles(self, player: int) -> typing.Set[Tile]:
        """
        Returns the player's fog-disproved tile set after lazily dropping stale entries: tiles that
        became discovered or visible since the neutral flood claimed them, or that gained hard
        'was really there' evidence (emergence events / tiles ever owned) - new evidence outranks
        an older voronoi claim.

        @param player:
        @return: the live disproved set (mutated in place by the purge)
        """
        disprovedTiles = self.fog_disproved_tiles_by_player[player]
        if len(disprovedTiles) == 0:
            return disprovedTiles
        uneliminated = self.uneliminated_emergence_events[player]
        unrecaptured = self.unrecaptured_emergence_events[player]
        everOwned = self.tiles_ever_owned_by_player[player]
        for tile in list(disprovedTiles):
            if (tile.discovered or tile.visible or tile in uneliminated
                    or tile in unrecaptured or tile in everOwned):
                disprovedTiles.discard(tile)
        return disprovedTiles

    def determine_tiles_to_fill_in(
            self,
            connectedDark: typing.Iterable[Tile],
            bannedTiles: typing.Set[Tile],
            tilesToConvertToAddTo: typing.Set[Tile],
            numTilesToFillIn: int,
            nonConvertibleTiles: typing.Set[Tile] | None = None,
            genDistMap: MapMatrixInterface[int] | None = None,
            maxGenReach: int | None = None,
            # tilesToPathButNotInclude: typing.Set[Tile]
    ):
        beforeCount = len(tilesToConvertToAddTo)
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
        # connectedDark is a set at most call sites. Iterating it directly makes equal-cost BFS and
        # fill choices depend on Python's per-process hash ordering, so equally plausible fog shapes
        # flip between identical runs. Establish stable tie-breaking before using it as BFS seeds.
        connectedDarkList = sorted(connectedDark, key=lambda t: t.tile_index)
        preseededConnectedDark = 0
        if nonConvertibleTiles is None:
            nonConvertibleTiles = set()
        skips = set(bannedTiles)
        skips.difference_update(connectedDarkList)
        for tile in connectedDarkList:
            if not tile.discovered and tile.player == -1 and tile not in nonConvertibleTiles:
                if maxGenReach is not None and genDistMap.raw[tile.tile_index] > maxGenReach:
                    continue
                tilesToConvertToAddTo.add(tile)
                preseededConnectedDark += 1

        numFillTilesNeeded = numTilesToFillIn
        bannedCount = sum(1 for _ in bannedTiles)
        logbook.info(
            f'FOG_DETERMINE_START turn={self.map.turn} connectedDark={len(connectedDarkList)} banned={bannedCount} '
            f'before={beforeCount} preseeded={preseededConnectedDark} afterPreseed={len(tilesToConvertToAddTo)} '
            f'numFillTilesNeeded={numFillTilesNeeded}')
        deferredVisionEdgeTileSet: typing.Set[Tile] = set()
        deferVisionBaseline: typing.Set[Tile] = set()

        def deferForeach(t: Tile):
            if not t.visible and t in skips:
                return True
            if t.player != -1 and t.visible and (not t.discoveredAsNeutral or self.map.team_ids_by_player_index[t.player] != self.map.friendly_team):
                return True
            deferVisionBaseline.add(t)
            return False

        SearchUtils.breadth_first_foreach_fast_no_neut_cities(self.map, self.map.players[self.map.player_index].tiles, 5, deferForeach)

        def is_vision_edge_tile(tile: Tile) -> bool:
            return tile in deferVisionBaseline

        def add_deferred_vision_edge_tiles_if_needed():
            deferredList = list(deferredVisionEdgeTileSet)
            if genDistMap is not None:
                # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_build_land_between_known_emergences:
                # genDist ties are common around a corridor; include position as the final key so
                # equal-distance filler cannot change shape solely because the set iteration seed changed.
                deferredList.sort(key=lambda t: (genDistMap.raw[t.tile_index], t.tile_index))
            for deferredTile in deferredList:
                if len(tilesToConvertToAddTo) >= numFillTilesNeeded:
                    return
                if deferredTile in nonConvertibleTiles:
                    continue
                if maxGenReach is not None and genDistMap.raw[deferredTile.tile_index] > maxGenReach:
                    continue
                tilesToConvertToAddTo.add(deferredTile)

        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_fog_fill_prefers_land_near_valid_general_positions__fills_19_0_over_17_16
        # and Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_flow_fog_land_out_from_predicted_general_location:
        # fill must remain one contiguous expansion of the connector while still preferring tiles
        # near the predicted general. The previous implementation collected BFS leaves and then
        # sorted them globally by genDist; a farther leaf could be selected without the parent that
        # made it reachable, painting disconnected one-army specks (4,18/3,16/7,11 in 1v_B408Lz).
        # This frontier expands in contiguous BFS layers and uses genDist as the ordering within
        # each layer. Every tile is selected only after the parent that reached it, so the
        # resulting quota blob cannot fragment.
        candidateFillTiles: typing.List[Tile] = []

        def collect_fill_candidates(allowNeutralCities: bool) -> None:
            frontier = SearchUtils.HeapQueue()
            visitedTiles: typing.Set[Tile] = set(skips)
            for connectedTile in connectedDarkList:
                if connectedTile in visitedTiles:
                    continue
                visitedTiles.add(connectedTile)
                connectedGenDist = genDistMap.raw[connectedTile.tile_index] if genDistMap is not None else 0
                frontier.put((0, connectedGenDist, connectedTile.tile_index, connectedTile))

            while frontier.queue:
                if len(tilesToConvertToAddTo) + len(candidateFillTiles) >= numFillTilesNeeded:
                    break
                currentLayer, _, _, currentTile = frontier.get()

                # Tests/test_FogLandBuilder.py test_should_prune_dead_fog_land_prediction_on_empty_discovery:
                # disproved tiles stay traversable so the fill can reach tiles beyond them, but they
                # are never converted. Tiles beyond maxGenReach are treated the same way.
                if (currentTile.player == -1
                        and currentTile not in tilesToConvertToAddTo
                        and not currentTile.isSwamp
                        and currentTile not in nonConvertibleTiles):
                    if maxGenReach is not None and genDistMap.raw[currentTile.tile_index] > maxGenReach:
                        pass
                    elif is_vision_edge_tile(currentTile):
                        if currentTile not in deferredVisionEdgeTileSet and currentTile not in connectedDark:
                            deferredVisionEdgeTileSet.add(currentTile)
                    else:
                        candidateFillTiles.append(currentTile)

                for adjacent in currentTile.movable:
                    if adjacent in visitedTiles:
                        continue
                    visitedTiles.add(adjacent)
                    if adjacent in skips:
                        continue
                    if (adjacent.isMountain
                            or (allowNeutralCities is False and adjacent.isCostlyNeutral)
                            or (not adjacent.discovered and adjacent.isNotPathable)):
                        continue
                    adjacentGenDist = genDistMap.raw[adjacent.tile_index] if genDistMap is not None else 0
                    frontier.put((currentLayer + 1, adjacentGenDist, adjacent.tile_index, adjacent))

        def drain_candidates_into_output() -> None:
            for candidateTile in candidateFillTiles:
                if len(tilesToConvertToAddTo) >= numFillTilesNeeded:
                    break
                tilesToConvertToAddTo.add(candidateTile)
            candidateFillTiles.clear()

        collect_fill_candidates(allowNeutralCities=False)
        drain_candidates_into_output()
        add_deferred_vision_edge_tiles_if_needed()
        if len(tilesToConvertToAddTo) < numFillTilesNeeded:
            logbook.error(f'unable to fill the requested {numFillTilesNeeded} numTilesToFillIn {numTilesToFillIn} tiles from {connectedDarkList}, (skips {skips}) allowing neutral cities...?')
            collect_fill_candidates(allowNeutralCities=True)
            drain_candidates_into_output()
            add_deferred_vision_edge_tiles_if_needed()
        if len(tilesToConvertToAddTo) < numFillTilesNeeded:
            # then we couldn't fully build the set?
            conDark = set(connectedDarkList)
            logbook.error(f'unable to fully build {numFillTilesNeeded} numFillTilesNeeded, {numTilesToFillIn} numTilesToFillIn the set of tiles...? '
                          f'\r\n{len(tilesToConvertToAddTo)} tilesToConvertToAddTo ({tilesToConvertToAddTo})'
                          f'\r\n{len(conDark)} connectedDark ({conDark})')
        logbook.info(
            f'FOG_DETERMINE_END turn={self.map.turn} before={beforeCount} after={len(tilesToConvertToAddTo)} '
            f'added={len(tilesToConvertToAddTo) - beforeCount} deferred={len(deferredVisionEdgeTileSet)}')

    def _check_over_elimination(self, player: int):
        """
        Sanity-check that the player still has viable general spawn candidates after a
        restriction. If none (or only an impossible one) remain, resets the candidate set
        to undiscovered tiles, bumps all recorded emergence distances, and re-limits once.
        Re-entrant resets for the same player are skipped to prevent infinite recursion
        (reset -> re-limit -> over-elimination -> reset).

        @param player: the player whose valid_general_positions were just restricted.
        """
        if player == -1:
            return
        # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
        # players dead lags a turn after a capture while capturedBy is set
        # immediately; a just-captured player's stale emergence events collapsed
        # their candidate set to one tile and force-pinned a phantom general.
        playerObj = self.map.players[player]
        if playerObj.dead or playerObj.capturedBy is not None:
            return
        if player == self.map.player_index:
            logbook.warning(f'Attempted _check_over_elimination for self {player} who is always visible...?')
            if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                raise AssertionError(f'Attempted _check_over_elimination for self {player} who is always visible...?')
            return
        if player in self.map.teammates:
            logbook.warning(f'Attempted _check_over_elimination for teammate {player} who is always visible...?')
            if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                raise AssertionError(f'Attempted _check_over_elimination for teammate {player} who is always visible...?')
            return

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
        # during the emergence scan, record the player and return so every emergence event is
        # processed into uneliminated_emergence_events before the reset+re-limit runs once per
        # player at the end of the scan.
        if self._defer_emergence_over_elim_checks:
            self._deferred_over_elim_players.add(player)
            return

        # Soft confidence-floor elimination runs inside the post-restriction
        # sanity check so a clause that empties the candidate set trips the
        # reset path immediately below; it no-ops for players already proven
        # over-eliminated (general_soft_elimination_disabled).
        self.eliminate_low_confidence_general_positions(player)

        validGenPos = self.valid_general_positions_by_player[player]
        numValid = 0
        lastValid = None
        genPos = self.map.pathable_tiles
        if self.map.valid_spawns:
            genPos = self.map.valid_spawns

        for tile in genPos:
            if tile.player >= 0 and tile.discovered and not tile.isGeneral:
                validGenPos.raw[tile.tile_index] = False
                continue
            if validGenPos.raw[tile.tile_index]:
                numValid += 1
                lastValid = tile

        mustResetAndIncrease = False
        if numValid == 0:
            mustResetAndIncrease = True
            logbook.error(f'having to reset general valid positions for p{player} due to over elimination')

        if numValid == 1:
            if lastValid.visible or lastValid.discovered:
                if not lastValid.isGeneral:
                    logbook.error(f'For player {player} we only have one valid tile left, {lastValid}, however we have already discovered that tile. Refusing to set gen position...')
                    mustResetAndIncrease = True
            else:
                logbook.info(f'SETTING THE ONLY VALID REMAINING TILE TO BE GENERAL {lastValid} for player p{player}')
                existingGen = self.map.generals[player]
                if not lastValid.isGeneral:
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_check_over_elimination_does_not_pin_over_known_enemy_general -
                    # live ffa bVK2OP478 t84: the emergence limit collapsed the candidate set to a lone
                    # fog tile while generals[player] still pointed at the server-revealed real
                    # general (7,7); force-pinning the survivor overwrote the KNOWN general with a
                    # fog guess and left a phantom isGeneral marker on the real tile. When a live
                    # general ref already exists, restore it into the candidate set instead of
                    # overwriting it - the collapse was the over-elimination.
                    if existingGen is not None and existingGen is not lastValid and existingGen.isGeneral:
                        logbook.error(f'For player {player} the only remaining valid tile {lastValid} conflicts with known general {existingGen}. Restoring the known general instead of pinning a fog guess...')
                        validGenPos.raw[existingGen.tile_index] = True
                    # UnitTests/test_ArmyInterceptionUnit.ArmyInterceptionUnitTests.test_should_correctly_value_intercept_from_general - combat tile 5,15 owned by p0 being set as general for p1
                    elif lastValid.player != -1 and lastValid.player != player:
                        logbook.error(f'For player {player} we only have one valid tile left, {lastValid}, however it is owned by player {lastValid.player}. Refusing to set gen position...')
                        mustResetAndIncrease = True
                    else:
                        lastValid.isGeneral = True
                        lastValid.player = player
                        self.map.generals[player] = lastValid
                        self.map.players[player].general = lastValid
                        # TEMPORARY DIAGNOSTIC (general-coloring investigation): record every
                        # general rebind and flag refs whose tile owner does not match the slot
                        logbook.info(
                            f'GENDIAG OVER-ELIM PIN t{self.map.turn}: generals[{player}]={lastValid} '
                            f'(oldOwner={lastValid.delta.oldOwner},v={lastValid.visible},d={lastValid.discovered})')
                elif lastValid.player != player:
                    logbook.error(f'For player {player} we only have one valid tile left, {lastValid}, however we think thats a different general...')
                    mustResetAndIncrease = True

        if mustResetAndIncrease:
            validTiles = self.map.pathable_tiles
            if self.map.valid_spawns:
                validTiles = self.map.valid_spawns
            restored = 0
            # Restore soft-eliminated candidates first: reaching the reset is
            # proof the confidence floors misfired for this player, so every
            # tile they removed comes back - regardless of predicted owner,
            # which the strict restore below filters on - and the soft
            # eliminator is disabled for this player for the rest of the game
            # (the soft analog of the +2 emergence-distance bump: the model
            # that over-eliminated gets weakened, not retried at the same
            # strength).
            softSet = self.soft_eliminated_general_tiles_by_player[player]
            for tile in softSet:
                if (not tile.discovered and not tile.isCity
                        and not tile.visible and not tile.isGeneral
                        and not validGenPos.raw[tile.tile_index]):
                    validGenPos.raw[tile.tile_index] = True
                    restored += 1
            if len(softSet) > 0:
                logbook.error(
                    f'p{player} over-elimination reset restored {restored} of '
                    f'{len(softSet)} soft-eliminated tiles; soft eliminator '
                    f'disabled for this player')
            softSet.clear()
            self.general_soft_elimination_disabled.add(player)
            for tile in validTiles:
                if not tile.discovered and not tile.isCity and not tile.visible and not tile.isGeneral and tile.player in (-1, player):
                    validGenPos.raw[tile.tile_index] = True
                    restored += 1
            if restored == 0:
                # UnitTests/test_fix_armytracker_crashes.py::ArmyTrackerCrashFixTests::test_over_elimination_reset_restores_undiscovered_tiles_owned_by_other_players
                # The strict reset above trusts fog-ownership predictions on undiscovered tiles
                # (tile.player in (-1, player)), but those predictions are exactly what can be wrong
                # - over-eliminating is proof our state is inconsistent. If no candidate survives the
                # strict filter, fall back to every undiscovered non-visible non-city non-general
                # tile regardless of predicted owner so the reset actually yields candidates.
                for tile in validTiles:
                    if not tile.discovered and not tile.isCity and not tile.visible and not tile.isGeneral:
                        validGenPos.raw[tile.tile_index] = True
                        restored += 1
                logbook.error(f'p{player} over-elimination reset restored 0 tiles under the strict ownership filter; broadened reset to all undiscovered tiles and restored {restored}')
            playerEvents = self.uneliminated_emergence_events[player]
            for tile, distance in list(playerEvents.items()):
                playerEvents[tile] = distance + 2
            if player in self._over_elimination_resets_in_progress:
                # UnitTests/test_fix_armytracker_crashes.py::ArmyTrackerCrashFixTests::test_re_limit_player_gen_locations_terminates_when_no_tiles_can_be_restored
                # re_limit_player_gen_locations -> _limit_general_position_to_within_tile_and_distance
                # -> _check_over_elimination can land right back here while a reset for this same
                # player is still on the stack; recursing again ping-ponged forever (RecursionError
                # in live games). The reset + distance bump above still ran, so unwind and let the
                # outermost reset finish instead of re-entering the re-limit.
                logbook.error(f'skipping re-entrant over-elimination re-limit for p{player}; the in-progress reset will continue unwinding')
                return
            # TODO why was this commented out?
            logbook.info(f'mustResetAndIncrease RE LIMITING INLINE (was commented out..?) for player {player}')
            self._over_elimination_resets_in_progress.add(player)
            try:
                self.re_limit_player_gen_locations(player, playerEvents)
            finally:
                self._over_elimination_resets_in_progress.discard(player)

    @classmethod
    def get_expected_enemy_expansion_path(
            cls,
            map: MapBase,
            enTile: Tile,
            general: Tile,
            negativeTiles: typing.Container[Tile] | None = None,
            maxTurns: int = 45,
            prioMatrix: MapMatrix | None = None,
            skipTiles: typing.Container[Tile] | None = None,
            noLog: bool = True,
    ) -> Path | None:
        if prioMatrix is None:
            prioMatrix = map.distance_mapper.get_tile_dist_matrix(general)

        def valueFunc(curTile, prioObj):
            dist, negCaps, negArmy, negPrioDist = prioObj
            if negArmy > 0:
                return None
            if dist == 0:
                return None

            # prefer one or two negative tiles if they get us to larger patches of capturable material (finds longer more realistic paths)
            weightedDist = dist + 2
            # weightedDist = dist
            distDiff = maxTurns - dist
            # if distDiff < 4 and negArmy < -10:  # and negPrioDist > -6
            if distDiff < 4 or negArmy > -10:  # and negPrioDist > -6
                weightedDist = dist

            val = (0 - negCaps / weightedDist, 0-negPrioDist, dist)
            # logbook.info(f'val {str(curTile)}: {str(val)}')
            return val

        def prioFunc(nextTile, prioObj):
            dist, negCaps, negArmy, negPrioDist = prioObj
            if negArmy > 0:
                return None

            prioDist = prioMatrix.raw[nextTile.tile_index]
            # if prioDist is None:
            #     return None

            if map.is_tile_on_team_with(nextTile, enTile.player):
                negArmy -= nextTile.army
            else:
                negArmy += nextTile.army
                if negativeTiles is None or nextTile not in negativeTiles:
                    if map.is_tile_on_team_with(nextTile, general.player):
                        negCaps -= 2.05
                    else:
                        negCaps -= 0.7

            negCaps -= 0.03 * prioDist - 0.10
            # negCaps -= 0.00001 * dist

            negArmy += 1

            return dist+1, negCaps, negArmy, 0-prioDist

        initDist = prioMatrix.raw[enTile.tile_index]
        path = SearchUtils.breadth_first_dynamic_max(
            map,
            {enTile: ((0, 0, 0 - enTile.army + 1, 0-initDist), 0)},
            maxDepth=maxTurns,
            valueFunc=valueFunc,
            priorityFunc=prioFunc,
            searchingPlayer=enTile.player,
            noNeutralCities=True,
            skipTiles=skipTiles,
            noLog=noLog,
        )

        return path

    def add_emergence_around_minimum_connected_tree(self, connectedTiles: typing.List[Tile], requiredTiles: typing.List[Tile], player: int):
        enPlayer = self.map.players[player]
        emergeMap = self.emergenceLocationMap[player]
        validMap = self.valid_general_positions_by_player[player]

        basis = enPlayer.tileCount - len(connectedTiles)
        factor = 1.0
        if len(requiredTiles) == 2:
            distBetween = len(connectedTiles)
            if distBetween > enPlayer.tileCount // 2:
                # then probably this is two forks and we div the dist by 2 ish
                logbook.info(f'Due to high dist between two emergence points, using high factor.')
                basis = basis // 2
                factor = 30.0
            elif distBetween > enPlayer.tileCount // 4:
                # then probably this is two forks and we div the dist by 2 ish
                logbook.info(f'Due to high dist between two emergence points, using high factor.')
                basis = 2 * basis / 3
                factor = 10.0
        elif basis > 15:
            basis = int(math.sqrt(basis) + 1)
        depth = basis

        def foreachFunc(tile: Tile):
            if validMap[tile]:
                emergeMap[tile] += factor

        SearchUtils.breadth_first_foreach(self.map, connectedTiles, depth, foreachFunc, noLog=True)

    def get_prediction_value_x_y(self, player: int, x: int, y: int) -> float:
        """
        Return the emergence value for the tile at x,y for player player

        @param player:
        @param x:
        @param y:
        @return:
        """

        return self.emergenceLocationMap[player].raw[self.map.GetTile(x, y).tile_index]

    def get_prediction_value(self, player: int, tile: Tile) -> float:
        """
        Return the emergence value for the tile for player player

        @param player:
        @param tile
        @return:
        """

        return self.emergenceLocationMap[player].raw[tile.tile_index]

    def _reset_player_emergences(self, player: int):
        self.emergenceLocationMap[player] = MapMatrix(self.map, 0.0)

    def reset_temp_tile_marked(self, curTile: Tile, noLog: bool = False):
        if not noLog:
            logbook.info(f'resetting wrong undisc fog guess {str(curTile)}')

        if curTile.player >= 0 and curTile.isCity and curTile in self.map.players[curTile.player].cities:
            self.map.players[curTile.player].cities.remove(curTile)

        self._flipped_by_army_tracker_this_turn.append((curTile.player, curTile))
        if curTile.player >= 0:
            self.dropped_fog_tiles_this_turn.add(curTile)

        self.map.reset_wrong_undiscovered_fog_guess(curTile)

    def get_unique_armies_by_player(self, player: int) -> typing.List[Army]:
        armiesIncl = set()
        armies = []
        for army in self.armies.values():
            if army.player != player:
                continue
            if army.name not in armiesIncl:
                armiesIncl.add(army.name)
                armies.append(army)

        return armies

    def _calculate_maximum_general_distance_for_raw_fog_standing_army(self, player: Player, armyInFog: int) -> int:
        cityCount = player.cityCount
        if cityCount < 0:
            cityCount = 0
        # walk backward through turn order till we go negative
        maxDist = 0
        armyLeft = armyInFog  # - (player.cityCount - 1) // 2  # for each 2 cities (after general), they must leave behind a 2 instead of a 1, so
        turn = self.map.turn
        while True:
            if armyLeft < 0:
                break
            if turn & 1 == 0:
                armyLeft -= cityCount

            if turn % 50 == 0:
                armyLeft -= player.tileCount - SearchUtils.count(player.tiles, lambda t: t.visible)

            turn -= 1
            maxDist += 1

        return maxDist

    def has_player_seen(self, player: int, tile: Tile):
        # TODO when building ever_owned with an updated tile, just also update a new ever_seen. Also convert both to mapmatrix probably..?
        everOwned = self.tiles_ever_owned_by_player[player]
        for v in tile.visibleTo:
            if v in everOwned:
                return True

        return False















