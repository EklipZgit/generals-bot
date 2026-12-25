from __future__ import annotations

import heapq
import typing
from collections import deque
from dataclasses import dataclass

import logbook

from Army import Army
from BoardAnalyzer import BoardAnalyzer
from Interfaces import MapMatrixInterface, TilePlanInterface
from MapMatrix import MapMatrix, MapMatrixSet
from Path import Path
from PerformanceTimer import PerformanceTimer
import SearchUtils
from Strategy import OpponentTracker
from ArmyTracker import ArmyTracker
from ViewInfo import OffenseAnalysisOverlay, TargetStyle
from base.client.map import MapBase, Tile
from Models import Move


class OffenseAnalysisMove(Move):
    """A selected hop carries its generating analysis until final move reconciliation."""

    __slots__ = ('original_move', 'analysis_overlay', 'offense_option')

    def __init__(
            self,
            move: Move,
            analysis_overlay: OffenseAnalysisOverlay,
            offense_option: OffensiveThreatOptionInfo | None = None,
    ) -> None:
        """Attach viewer provenance without changing the proposed move."""
        super().__init__(move.source, move.dest, move.move_half)
        self.army_moved = move.army_moved
        self.non_friendly = move.non_friendly
        self.original_move: Move = move
        self.analysis_overlay: OffenseAnalysisOverlay = analysis_overlay
        self.offense_option: OffensiveThreatOptionInfo | None = offense_option


class OffensiveThreatOptionInfo(TilePlanInterface):
    __slots__ = (
        'path',
        'econValue',
        'turns',
        'chance_of_interception',
        'forced_army_info_by_tile_index',
        'damage_prevented',
        'is_kill_threat',
        'is_city_threat',
        'raw_capture_econ_value',
        'forcing_turns',
        'target_pivot_tile',
        'split_sub_option',
        'double_back_path',
        'probable_capture_tiles',
        '_tileSet',
        '_tileList',
        'requiredDelay',
        'scout_reveals',
        'analysis_overlay',
        'forcing_intercept_paths',
    )

    def __init__(
            self,
            path: Path,
            chance_of_interception: float,
            forced_army_info_by_tile_index: dict[int, tuple[Army, Tile, int]],
            damage_prevented: float,
            is_kill_threat: bool,
            is_city_threat: bool,
            forcing_turns: int,
            target_pivot_tile: Tile,
            split_sub_option: OffensiveThreatOptionInfo | None = None,
            double_back_path: Path | None = None,
            probable_capture_tiles: set[Tile] | None = None,
            requiredDelay: int = 0,
            scout_reveals: frozenset[Tile] = frozenset(),
            analysis_overlay: OffenseAnalysisOverlay | None = None,
            forcing_intercept_paths: tuple[tuple[Army, Path], ...] = (),
    ):
        self.path: Path = path
        if path is None or path.start is None:
            raise Exception(f"Wtf, dont pass offensive threat a bad path :V {path}")

        self.econValue: float = 0.0
        self.turns: int = 0
        self.chance_of_interception: float = chance_of_interception
        """
        between 0 and 1. How likely we think the enemy is to be able to intercept our offense without us having the chance to dodge 
        (or our dodge leaving nowhere to go but somewhere not capturing enemy tiles).
        """

        self.forced_army_info_by_tile_index: dict[int, tuple[Army, Tile, int]] = forced_army_info_by_tile_index
        """
        the lookup table from tile_index of the Army's CURRENT tile mapped to the army object, the tile we believe we'll force it onto 
        before we need to give up the threat (the tile we expect it to be on at the end of executing this options path), 
        and the number of turns of forced moves we forced out of that army.
        """

        self.damage_prevented: float = damage_prevented
        """
        similar to ArmyInterceptionOptions damage blocked, this is the amount of the econValue of this plan that we expect to come from 
        forcing the enemy to waste moves traversing their own land (or neutral land) rather than capturing our land 
        (or neutral land, if forcing them to move over their own tiles).
        """

        self.is_kill_threat: bool = is_kill_threat
        """
        if true, means that if the enemy ignores this threat with the armies_forced, then we expect to be able to kill the enemy due to 
        their other armies / general amount being out of position / knowably too small to defend
        """

        self.is_city_threat: bool = is_city_threat
        """
        if true, means that if the enemy ignores this threat then we will capture their city for some amount of time. 
        If both this and is_kill_threat are false, then our threat is simply an econ damage threat - EG
        """

        self.raw_capture_econ_value: float = 0.0
        """
        the raw econ value of the captures we expect to make in this threat (some of which will be from a concrete path, 
        and some of which may be fuzzy flow-island-style army sink assumed captures like we do with FlowExpands gather capture planning)
        """

        self.forcing_turns: int = forcing_turns
        """
        the number of turns down the path this threat can make while still generating a valid threat against the target. 
        Once we reach a point where we've burned enough army that we couldn't turn to attack the target and capture it successfully, 
        we are no longer forcing the opponent to chase and they can resume capturing our tiles and trade capture-for-capture with us 
        as we no longer generate a threat stronger than captures. 
        This is useful for calculating how much defensive time we can buy with a threat etc.
        """

        self.target_pivot_tile: Tile = target_pivot_tile
        """
        the threat point that this offensive plan revolves around. For example if we're going to run around a mountain range to circle 
        long-way to their general on the other side, in order to force their army to retraverse their own tiles to defend the general 
        on a shorter path than our long-threat, then this pivot tile would be their general. 
        If we're doing something similar but feinting towards a city / dodge-circling-for a city, then that city would be the pivot point. 
        Pivot points are almost always high value targets. Occasionally you might pivot around enemy land to force an enemy army to stop 
        capturing neutrals while dodging their army, I suppose, but that seems contrived.
        """

        self.split_sub_option: OffensiveThreatOptionInfo | None = split_sub_option
        """
        If path contains a move_half, then this should be the expected threat+path of the splits remaining army (acting as though we 
        continued moving this army while enemy chases instead of them chasing the other path). We will use splits when there are multiple 
        threat generating options and the threat can be generated. Because these are a threat generated later by the first threat they 
        are not options on their own, but can be threatening a different target than the parent offensive threat (but generally will still 
        be dodging the same forced_armies). offensive threats that have a split will generally also have the option not to split, 
        so both variants of the top level option (one with sub option and the other without) may be generated.
        """

        self.double_back_path: Path | None = double_back_path
        """
        if by the end of our initial path we still have army left, this is the continued-capture option that we have 
        (generally 90 degree'ing away from the enemy-army-forced-to-tile and then doubling back along any remaining uncaptured enemy land, 
        continuing to move away from that end-location).
        """

        self.probable_capture_tiles: set[Tile] = probable_capture_tiles if probable_capture_tiles is not None else set()
        """
        The set of tiles we think we might capture approximately as part of this offensive plan. Will be some grouping of tiles that 
        continues to receed from the armies we are dodging, probably usually in the reverse direction from the path, since the path should 
        go until the move before that path is expected to be intercepted. These tiles would then be the potential double back path 
        while still maintaining a threatening distance to the target_pivot_tile. These may be more than the amount of moves in the plan. 
        Path + these tiles should equal the length of the offensive plan. Placeholder for now, may not end up used.
        """

        self.requiredDelay: int = requiredDelay
        self.scout_reveals: frozenset[Tile] = scout_reveals
        """
        Hidden general-position hypotheses this route's 3x3 vision would reveal.
        Information is priced at one tile-econ per distinct uneliminated candidate
        (each candidate counts once no matter how many vantage tiles see it), with
        no kill-threat doubling - scouting wins a move that takes no land because
        a reveal can disprove a possible spawn or locate the general.
        """
        self.analysis_overlay: OffenseAnalysisOverlay | None = analysis_overlay
        self.forcing_intercept_paths: tuple[tuple[Army, Path], ...] = forcing_intercept_paths
        """
        Per-blocker forecast walks onto the live attack corridor, populated only on
        evasion options generated for a certified kill threat. The Paths are shared
        with the option's clones and treated as immutable; consumers clone before
        applying them to tracker state.
        """
        self._tileSet: set[Tile] | None = None
        self._tileList: list[Tile] | None = None

        self.recalculate_values()

    def recalculate_values(self) -> None:
        """
        Recalculates the econ values for this threat option.
        Sets raw_capture_econ_value = self.path.econValue + self.double_back_path?.econValue ?? 0
        Sets econValue to be raw_capture_econ_value + damage_prevented + len(scout_reveals)
        """
        self.raw_capture_econ_value = self.path.econValue
        if self.double_back_path is not None:
            self.raw_capture_econ_value += self.double_back_path.econValue

        self.econValue = self.raw_capture_econ_value + self.damage_prevented + len(self.scout_reveals)
        self.turns = self.path.length
        if self.double_back_path is not None:
            self.turns += self.double_back_path.length

    @property
    def length(self) -> int:
        return self.turns


    def __iter__(self) -> typing.Iterator:
        return iter(self.path)

    @property
    def tiles(self) -> typing.Iterable[Tile]:
        return iter(self.path.tiles)

    @property
    def tileSet(self) -> typing.Set[Tile]:
        if self._tileSet is None:
            self._tileSet = set(self.tileList)
        return self._tileSet

    @property
    def tileList(self) -> typing.List[Tile]:
        if self._tileList is None:
            self._tileList = self.path.tileList.copy()
            if self.double_back_path is not None:
                self._tileList.extend(self.double_back_path.tileList)
        return self._tileList


    def get_move_list(self) -> typing.List[Move]:
        return self.path.get_move_list()

    def _with_analysis(self, move: Move | None) -> Move | None:
        """Tag the concrete first hop so only actually chosen plans override the viewer."""
        if move is not None and self.analysis_overlay is not None:
            return OffenseAnalysisMove(move, self.analysis_overlay, self)
        return move

    def get_first_move(self) -> Move | None:
        """Return the first hop, tagged with its offensive analysis when available."""
        return self._with_analysis(self.path.get_first_move())

    def pop_first_move(self) -> Move | None:
        """Pop the first hop, tagged with its offensive analysis when available."""
        return self._with_analysis(self.path.pop_first_move())

    def __str__(self):
        return f'off {self.str_start()}: {self.econValue:.2f}v/{self.turns}t ({self.econValue / max(1, self.turns):.2f}vt), {self.str_details()}'

    def str_start(self):
        return f'{self.path.tileList[0]}>{self.path.tileList[1] if len(self.path.tileList) > 1 else "?"}..{self.path.tail.tile}@{self.target_pivot_tile}'

    def str_details(self):
        return f'int%{self.chance_of_interception:.2f}, dmg{self.damage_prevented:.1f}, kill{self.is_kill_threat}, city{self.is_city_threat}, force{self.forcing_turns}'

    def str_no_vals(self):
        return f'{self.str_start()}: {self.str_details()}'

    def __repr__(self):
        return f'{str(self)}, path {self.path}'

    def clone(self) -> OffensiveThreatOptionInfo:
        clone = OffensiveThreatOptionInfo(
            self.path.clone(),
            self.chance_of_interception,
            dict(self.forced_army_info_by_tile_index),
            self.damage_prevented,
            self.is_kill_threat,
            self.is_city_threat,
            self.forcing_turns,
            self.target_pivot_tile,
            self.split_sub_option.clone() if self.split_sub_option is not None else None,
            self.double_back_path.clone() if self.double_back_path is not None else None,
            set(self.probable_capture_tiles),
            self.requiredDelay,
            self.scout_reveals,
            self.analysis_overlay,
            self.forcing_intercept_paths,
        )
        clone.econValue = self.econValue
        clone.turns = self.turns
        clone.raw_capture_econ_value = self.raw_capture_econ_value
        clone._tileList = self._tileList
        clone._tileSet = self._tileSet
        return clone


class OffenseAnalyzerPolicy:
    """
    Tunable constants for the offense analyzer.
    Defaults were confirmed by the prompter.
    """
    # Section A
    FOG_CANDIDATE_PLAY_AREA = 'core'  # use board_analysis.core_play_area_matrix
    MIN_FOG_SOURCE_SEPARATION = 5  # path-tile distance each purple fog source must be from every other selected source.
    FOG_ARMY_ASSOCIATION_DISTANCE = MIN_FOG_SOURCE_SEPARATION  # locked to the source separation constant for now.

    # Section B
    REVERSE_THREAT_BASE_CAPTURE_COST = 1  # base army at pivot is pivot.army + REVERSE_THREAT_BASE_CAPTURE_COST.

    # Section D
    FRIENDLY_COUNTER_USE_PLAYER_ONLY = False  # count all teammate tiles as friendly_tiles_traversed.

    # Section E
    STAGE_ONE_ECON_VALUE_INCLUDES_DAMAGE_PREVENTED = True  # econValue = raw_capture_econ_value + enemy_forced_damage.


@dataclass(slots=True)
class AnticipatedFogDistanceData:
    anticipated_army_value: float
    distance_matrix: MapMatrixInterface[int]


@dataclass(slots=True)
class PivotDistanceData:
    distance_matrix: MapMatrixInterface[int]
    army_needed_to_maintain_threat: MapMatrixInterface[float]


@dataclass(slots=True)
class FriendlyArmyDistData:
    distance_matrix: MapMatrixInterface[int]
    enemy_capture_count_matrix: MapMatrixInterface[int]
    army_remaining_matrix: MapMatrixInterface[int]


@dataclass(slots=True)
class CollectiveState:
    current_tile: Tile
    original_team_id: int
    source_tile: Tile
    distance: int
    army_remaining: float
    neutral_tiles_captured: int
    target_player_tiles_traversed: int
    friendly_tiles_traversed: int
    neutral_tiles_traversed: int

    def __lt__(self, other: CollectiveState) -> bool:
        return (
            self.distance,
            self.source_tile.tile_index,
            self.current_tile.tile_index,
        ) < (
            other.distance,
            other.source_tile.tile_index,
            other.current_tile.tile_index,
        )


@dataclass(slots=True, eq=False)
class StageOneState:
    current_tile: Tile
    previous_tile: Tile | None
    source_tile: Tile
    distance_from_start: int
    friendly_army_remaining: float
    target_player_tiles_traversed: int
    neutral_tiles_traversed: int
    pivot_tile: Tile
    parent: StageOneState | None


@dataclass(slots=True)
class OffenseEvasionResult:
    """Safe space and economic options for one observed tactical position."""

    friendly_abusable: MapMatrixSet
    enemy_contact_turns: MapMatrixInterface[int]
    options: list[OffensiveThreatOptionInfo]
    overlay: OffenseAnalysisOverlay
    # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_avoid_contested_tiles_on_low_chance_quick_kill:
    # None is an ordinary evasion result; an empty dict means low-QK screening ran and found no safe kill.
    safe_kill_paths: dict[Tile, Path] | None = None
    # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_expandable_tiles:
    # largest blocker stack size (Army.value + 1 = tile army) so build_expansion_plan can tell
    # a stack that out-muscles every blocker (keep it in FlowExpansion) from one that cannot.
    max_blocker_army: int = 0

    def allows_dive(self, path: Path) -> bool:
        """Certify each move at its actual arrival time, not another stack's ETA."""
        return path.length > 0 and all(
            tile in self.friendly_abusable and turn < self.enemy_contact_turns[tile]
            for turn, tile in enumerate(path.tileList[1:], 1 + path.requiredDelay)
        )


type EvasionPriority = tuple[int, float, int, int, int, int, int, int, int]


class OffenseAnalyzer(object):
    __slots__ = (
        'map',
        'board_analysis',
        'army_tracker',
        'opponent_tracker',
        'timer',
        'log_debug',
        'target_player',
        'target_player_expected_general_location',
        'friendly_team_id',
        'target_team_id',
        'anticipated_fog_armies',
        'all_en_armies_distance_matrix',
        'pivot_distances_by_tile_map',
        'all_pivots_distance_matrix',
        'friendly_army_dist_data',
        'offensive_tile_team_matrix',
        'offensive_tile_army_source_matrix',
        'offensive_tile_army_value_matrix',
        'offensive_num_friendly_traversed_matrix',
        'offensive_num_target_traversed_matrix',
        'offensive_num_neutral_traversed_matrix',
        'offensive_tile_distance_matrix',
    )

    def __init__(
            self,
            map: MapBase,
            boardAnalysis: BoardAnalyzer,
            armyTracker: ArmyTracker,
            opponentTracker: OpponentTracker,
            timer: PerformanceTimer,
            useDebugLogging: bool = False,
    ):
        self.map: MapBase = map
        self.board_analysis: BoardAnalyzer = boardAnalysis
        self.army_tracker: ArmyTracker = armyTracker
        self.opponent_tracker: OpponentTracker = opponentTracker
        self.timer: PerformanceTimer = timer
        self.log_debug: bool = useDebugLogging

        self.target_player: int = -1
        self.target_player_expected_general_location: Tile | None = None
        self.friendly_team_id: int = -1
        self.target_team_id: int = -1
        self.anticipated_fog_armies: dict[Tile, AnticipatedFogDistanceData] = {}
        self.all_en_armies_distance_matrix: MapMatrixInterface[int] | None = None
        self.pivot_distances_by_tile_map: dict[Tile, PivotDistanceData] = {}
        self.all_pivots_distance_matrix: MapMatrixInterface[int] | None = None
        self.friendly_army_dist_data: dict[Tile, FriendlyArmyDistData] = {}
        self.offensive_tile_team_matrix: MapMatrixInterface[int] | None = None
        self.offensive_tile_army_source_matrix: MapMatrixInterface[int | None] | None = None
        self.offensive_tile_army_value_matrix: MapMatrixInterface[float] | None = None
        self.offensive_num_friendly_traversed_matrix: MapMatrixInterface[int] | None = None
        self.offensive_num_target_traversed_matrix: MapMatrixInterface[int] | None = None
        self.offensive_num_neutral_traversed_matrix: MapMatrixInterface[int] | None = None
        self.offensive_tile_distance_matrix: MapMatrixInterface[int] | None = None

    def get_offense_options(
            self,
            bot,
            turns_left_in_cycle: int,
    ) -> list[OffensiveThreatOptionInfo]:
        """
        Returns a list of offensive threat options for the given bot state.
        """
        self._reset_analysis_state()
        self.target_player = bot.targetPlayer
        self.target_player_expected_general_location = bot.targetPlayerExpectedGeneralLocation
        self.friendly_team_id = self.map.team_ids_by_player_index[self.map.player_index]

        if self.target_player == -1:
            return []

        self.target_team_id = self.map.team_ids_by_player_index[self.target_player]

        with self.timer.begin_move_event('OffenseAnalyzer anticipated fog armies'):
            self._build_anticipated_fog_armies(bot)
        with self.timer.begin_move_event('OffenseAnalyzer all enemy armies distance matrix'):
            self._build_all_en_armies_distance_matrix()
        with self.timer.begin_move_event('OffenseAnalyzer pivot distances'):
            self._build_pivot_distances()
        with self.timer.begin_move_event('OffenseAnalyzer all pivots distance matrix'):
            self._build_all_pivots_distance_matrix()
        with self.timer.begin_move_event('OffenseAnalyzer friendly army dist'):
            self._build_friendly_army_dist()
        with self.timer.begin_move_event('OffenseAnalyzer collective offensive space'):
            self._build_collective_offensive_space()
        with self.timer.begin_move_event('OffenseAnalyzer stage-one interception paths'):
            return self._build_stage_one_interception_paths()

    @staticmethod
    def find_evasion_blockers(
            map: MapBase,
            target_player: int,
            source: Tile,
            targets: tuple[Tile, ...],
            quick_kill: Path,
            projected_remainder: float,
            armies: typing.Iterable[Army],
    ) -> tuple[Army, ...]:
        """Find known off-route stacks that could erase the quick-kill margin."""
        # UnitTests/test_OffenseAnalyzer.py: test_evasion_selects_equal_blockers_inside_manhattan_margin
        min_x = min(source.x, min(tile.x for tile in targets))
        max_x = max(source.x, max(tile.x for tile in targets))
        min_y = min(source.y, min(tile.y for tile in targets))
        max_y = max(source.y, max(tile.y for tile in targets))
        blockers: list[Army] = []
        for army in armies:
            if (army.scrapped or army.player < 0 or not map.is_player_on_team_with(army.player, target_player)
                    or army.value <= 0 or army.value < projected_remainder or army.tile in quick_kill.tileSet):
                continue
            tile = army.tile
            if max(0, min_x - tile.x, tile.x - max_x) + max(0, min_y - tile.y, tile.y - max_y) <= 2:
                blockers.append(army)
        blockers.sort(key=lambda army: army.tile.tile_index)
        return tuple(blockers)

    # Tests/test_OffenseAnalyzer.py::test_should_keep_forcing_after_enemy_blocker_enters_fog
    def get_forced_fog_intercept_paths(self, blockers: tuple[Army, ...], attack: Path) -> tuple[tuple[Army, Path], ...]:
        """Forecast each hidden blocker's shortest affordable preemption walk onto the attack corridor.

        For every nonvisible blocker concretely seen within the last 5 turns, a BFS
        over legal moves (tile.movable, excluding obstacles, unpathable tiles, and
        neutral cities) finds the corridor tile it could reach no later than our
        attack arrives there (ETA normalized by attack.requiredDelay). Candidates
        are ordered by (enemy ETA, continuation of the blocker's last observed
        heading, friendly arrival, tile index), capped at
        min(6, attack.length) steps, and priced hop-by-hop from the blocker's own
        army.value - a single hypothesis cannot spend more than it currently holds.
        The fog board is never mutated; the forecast is returned for the caller to
        publish as an expectedPath.
        """
        attack_tiles = attack.tileList
        if not attack_tiles:
            return ()
        arrival_by_tile = {tile: i + attack.requiredDelay for i, tile in enumerate(attack_tiles)}
        max_walk = min(6, attack.length)
        forcing_paths: list[tuple[Army, Path]] = []
        for army in blockers:
            if army.tile.visible or army.scrapped:
                continue
            if army.last_seen_turn <= 0 or not 0 < self.map.turn - army.last_seen_turn <= 5:
                continue
            if (army.entangledValue if army.entangledValue is not None else army.value) <= 0:
                continue

            start = army.tile
            previous = army.path.tail.prev if army.path is not None and army.path.tail is not None else None
            dx = 0 if previous is None else start.x - previous.tile.x
            dy = 0 if previous is None else start.y - previous.tile.y
            if abs(dx) + abs(dy) != 1:
                dx = dy = 0
            dist: dict[Tile, int] = {start: 0}
            parent: dict[Tile, Tile] = {}
            queue: deque[Tile] = deque([start])
            contacts: list[tuple[int, int, int, int, Tile]] = []
            while queue:
                current = queue.popleft()
                current_dist = dist[current]
                arrival = arrival_by_tile.get(current)
                if current is not start and arrival is not None and current_dist <= arrival:
                    # Equally fast interceptions favor continuing the chase's last heading over turning.
                    forward = (current.x - start.x) * dx + (current.y - start.y) * dy
                    contacts.append((current_dist, -forward, arrival, current.tile_index, current))
                if current_dist >= max_walk:
                    continue
                neighbors = sorted(
                    (t for t in current.movable
                     if not t.isObstacle and not t.isNotPathable and not (t.isCity and t.player < 0)),
                    key=lambda t: t.tile_index)
                for nxt in neighbors:
                    if nxt in dist:
                        continue
                    dist[nxt] = current_dist + 1
                    parent[nxt] = current
                    queue.append(nxt)

            for _eta, _heading, _arrival, _index, intercept_tile in sorted(contacts, key=lambda entry: entry[:4]):
                walk = [intercept_tile]
                while walk[-1] is not start:
                    walk.append(parent[walk[-1]])
                walk.reverse()
                movable = float(army.value)
                affordable = True
                for tile in walk[1:]:
                    if tile.player >= 0 and self.map.is_player_on_team_with(army.player, tile.player):
                        movable += tile.army - 1
                    else:
                        movable -= tile.army + 1
                    if movable <= 0:
                        affordable = False
                        break
                if not affordable:
                    continue
                forecast = Path()
                for tile in walk:
                    forecast.add_next(tile)
                forecast.value = movable
                forcing_paths.append((army, forecast))
                break
        return tuple(forcing_paths)

    def analyze_evasion(
            self,
            friendly_sources: tuple[Tile, ...],
            blockers: tuple[Army, ...],
            target_player: int,
            targets: tuple[Tile, ...],
            has_kill_threat: bool,
            intergeneral_distance: int,
            turns_left: int,
            move_blocked: typing.Callable[[Tile, Tile], bool] | None = None,
            scout_general_positions: bool = False,
            skip_tiles: typing.AbstractSet[Tile] = frozenset(),
            *,
            allow_trailing_contact: bool = False,
    ) -> OffenseEvasionResult:
        """Generate capture routes that keep the moving stack out of interception range.

        With scout_general_positions, targets are hidden general-position hypotheses and
        options are scored by the distinct candidates their 3x3 vision reveals instead of
        requiring captures; skip_tiles removes tiles from the safe route layer entirely.
        allow_trailing_contact can use a one-move lead for moving captures, not for dives.
        """
        # UnitTests/test_OffenseAnalyzer.py: test_evasion_uses_both_friendly_sources_and_both_blockers,
        # test_evasion_prices_current_threat_for_entire_path,
        # test_evasion_selects_equal_blockers_inside_manhattan_margin, and
        # test_evasion_scouts_hidden_general_without_capturing_land.
        self._reset_analysis_state()
        self.target_player = target_player
        self.friendly_team_id = self.map.friendly_team
        self.target_team_id = self.map.team_ids_by_player_index[target_player]
        # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_expandable_tiles:
        # Army.value excludes the 1 that cannot move, so +1 recovers each blocker's tile army;
        # build_expansion_plan compares this against the source stack to decide FE exclusion.
        max_blocker_army = max((army.value + 1 for army in blockers), default=0)
        seeds = {tile: (self.friendly_team_id, float(tile.army - 1)) for tile in friendly_sources}
        for army in blockers:
            seeds[army.tile] = (self.target_team_id, float(army.value))
        contested_tiles: set[Tile] = set()
        trailing_tiles: set[Tile] | None = set() if allow_trailing_contact else None
        enemy_contact_turns = self._build_collective_offensive_space(seeds, contested_tiles, trailing_tiles)
        ownership = self.offensive_tile_team_matrix
        assert ownership is not None
        overlay = OffenseAnalysisOverlay(
            ownership, frozenset(contested_tiles), self.friendly_team_id,
            self.map.player_index, target_player, friendly_sources,
            tuple(army.tile for army in blockers),
        )
        safe = MapMatrixSet(self.map, (
            tile for tile in self.map.tiles_by_index
            if ownership.raw[tile.tile_index] == self.friendly_team_id and not tile.isObstacle and not tile.isNotPathable
            and tile not in skip_tiles
        ))
        options: list[OffensiveThreatOptionInfo] = []
        if not friendly_sources or turns_left <= 0 or (not targets and (has_kill_threat or scout_general_positions)):
            return OffenseEvasionResult(safe, enemy_contact_turns, options, overlay, max_blocker_army=max_blocker_army)

        reveal_masks: dict[Tile, int] = {}
        if scout_general_positions:
            # Only still-hidden, non-obstacle hypotheses carry information value; a lone
            # remaining candidate is a determined general and needs no scouting search.
            targets = tuple(sorted(
                {tile for tile in targets
                 if not tile.discovered and not tile.visible and not tile.isObstacle},
                key=lambda tile: tile.tile_index))
            if len(targets) < 2:
                return OffenseEvasionResult(safe, enemy_contact_turns, options, overlay, max_blocker_army=max_blocker_army)
            # tile.adjacents is the simulator's symmetric 3x3 vision and includes the
            # tile itself, so stepping onto a candidate also counts as revealing it.
            for bit, target in enumerate(targets):
                for vantage in target.adjacents:
                    reveal_masks[vantage] = reveal_masks.get(vantage, 0) | (1 << bit)

        sources = sorted(friendly_sources, key=lambda tile: tile.tile_index)
        # Tests/test_OffensiveMicro.py::OffensiveMicroTests.test_should_not_prefer_intercept_when_can_just_tile_trade_while_ahead:
        # A pursuer can be adjacent without reaching the same tile this turn. Let
        # the stack keep its one-turn lead, but don't certify those tiles for dives.
        route_space = safe
        if trailing_tiles:
            trailing_tiles.difference_update(skip_tiles)
            route_space = MapMatrixSet(self.map, (*safe, *trailing_tiles))
        # Distance-first ordering alone still permits detours. Use a shortest
        # safe-space layer from each source to prevent reversals and loops.
        layers = {
            tile.tile_index: SearchUtils.build_distance_map_matrix_include_set(self.map, [tile], route_space)
            for tile in sources
        }
        # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_avoid_contested_tiles_on_low_chance_quick_kill:
        # low-chance kill screening still needs goal-aware queue ordering even though its
        # capture options are priced as ordinary non-kill threats.
        target_distances = (
            SearchUtils.build_distance_map_matrix(self.map, targets)
            if targets and (has_kill_threat or not scout_general_positions) else None)
        mid_distance = intergeneral_distance / 2

        # Tests/test_OffensiveMicro.py::OffensiveMicroTests.test_should_not_prefer_intercept_when_can_just_tile_trade_while_ahead:
        # Don't trade away the escape buffer for a denser capture line when a
        # stronger blocker can immediately chase it.
        quiet_sources = {
            source.tile_index for source in sources
            if trailing_tiles and any(army.value >= source.army - 1 for army in blockers)
            and any(adj in safe and enemy_contact_turns[adj] > 1 for adj in source.movable)
        }

        def priority(tile: Tile, previous: EvasionPriority) -> EvasionPriority | None:
            """Advance the stack one affordable hop in its shortest safe layer."""
            steps, _, neg_econ, _, neg_army, source_index, previous_index, revealed_mask, _ = previous
            steps += 1
            index = tile.tile_index
            if (tile not in route_space or layers[source_index].raw[index] != steps
                    or enemy_contact_turns.raw[index] < steps
                    or (enemy_contact_turns.raw[index] == steps and (trailing_tiles is None or tile not in trailing_tiles))
                    or (steps == 1 and source_index in quiet_sources and enemy_contact_turns.raw[index] <= 1)
                    or (move_blocked is not None and move_blocked(self.map.tiles_by_index[previous_index], tile))):
                return None
            army = -neg_army - 1
            if tile.player >= 0 and self.map.is_player_on_team(tile.player, self.friendly_team_id):
                army += tile.army
                econ = -neg_econ
            else:
                army -= tile.army
                econ = -neg_econ + (2 if tile.player >= 0 and self.map.is_player_on_team(tile.player, self.target_team_id) else 1)
            if army <= 0:
                return None
            distance = target_distances.raw[index] if target_distances is not None else 0
            bonus = min(5.0, max(0.0, mid_distance - distance)) if has_kill_threat else 0.0
            new_mask = revealed_mask | reveal_masks.get(tile, 0)
            new_reveals = (new_mask ^ revealed_mask).bit_count()
            return steps, -(econ + bonus) - new_mask.bit_count(), -econ, distance, -army, source_index, index, new_mask, new_reveals

        def value(tile: Tile, state: EvasionPriority) -> tuple[float, int, int, int, int, int] | None:
            """Keep useful prefixes and rank equal-length routes like the queue."""
            steps, neg_score, neg_econ, distance, neg_army, _, tile_index, revealed_mask, new_reveals = state
            if steps == 0 or (scout_general_positions and not new_reveals) or (not scout_general_positions and neg_econ == 0):
                return None
            if trailing_tiles and tile in trailing_tiles and enemy_contact_turns[tile] == steps:
                # We cannot stop one move ahead of the pursuer without another exit.
                if not any(priority(adj, state) is not None for adj in tile.movable):
                    return None
            return -neg_score, -neg_econ, -distance, -neg_army, revealed_mask.bit_count(), -tile_index

        def path_army(path: Path, score: tuple[float, int, int, int, int, int]) -> float:
            """Expose the army left over, not the capture or proximity score."""
            return float(score[3])

        start_tiles: dict[Tile, tuple[EvasionPriority, int]] = {
            tile: ((0, 0.0, 0, 0, -tile.army, tile.tile_index, tile.tile_index, 0, 0), 0)
            for tile in sources
        }
        def search(starts: dict[Tile, tuple[EvasionPriority, int]]) -> dict[Tile, list[Path]]:
            """Find valued capture paths with the current first-hop constraints."""
            return SearchUtils.breadth_first_dynamic_max_per_tile_per_distance(
                self.map, starts, value, maxTime=0.010, maxTurns=turns_left, maxDepth=turns_left,
                noNeutralCities=True, searchingPlayer=self.map.player_index, priorityFunc=priority,
                useGlobalVisitedSet=False, pathValueFunc=path_army, maxIterations=4096,
            )

        paths_by_source = search(start_tiles)
        retry_sources = {
            source: start for source, start in start_tiles.items()
            if source.tile_index in quiet_sources and not paths_by_source.get(source)
        }
        if retry_sources:
            quiet_sources.difference_update(source.tile_index for source in retry_sources)
            paths_by_source.update(search(retry_sources))
        for source in sources:
            for path in paths_by_source.get(source, []):
                path.econValue = float(sum(
                    0 if tile.player >= 0 and self.map.is_player_on_team(tile.player, self.friendly_team_id)
                    else 2 if tile.player >= 0 and self.map.is_player_on_team(tile.player, self.target_team_id)
                    else 1 for tile in path.tileList[1:]
                ))
                assert path.tail is not None
                pivot = min(targets, key=lambda tile: (self.map.get_distance_between(path.tail.tile, tile), tile.tile_index), default=path.tail.tile)
                scout_reveals = frozenset()
                if scout_general_positions:
                    # Source adjacency is never awarded: only tiles the stack actually
                    # moved onto (tileList[1:]) contribute vision.
                    reveal_mask = 0
                    for tile in path.tileList[1:]:
                        reveal_mask |= reveal_masks.get(tile, 0)
                    scout_reveals = frozenset(
                        target for bit, target in enumerate(targets) if reveal_mask & (1 << bit))
                # The threat is live now: the opponent must spend moves answering it
                # or we can abandon this forecast and dive. Do not discount later
                # captures because the forecast's ending stack could not still kill.
                # In v1 one point of capture econ prices one point of their forgone econ.
                options.append(OffensiveThreatOptionInfo(
                    path=path,
                    chance_of_interception=0.0,
                    forced_army_info_by_tile_index={},
                    damage_prevented=path.econValue if has_kill_threat else 0.0,
                    is_kill_threat=has_kill_threat,
                    is_city_threat=False,
                    forcing_turns=0,
                    target_pivot_tile=pivot,
                    scout_reveals=scout_reveals,
                    analysis_overlay=overlay,
                ))
        return OffenseEvasionResult(safe, enemy_contact_turns, options, overlay, max_blocker_army=max_blocker_army)

    def _reset_analysis_state(self) -> None:
        """
        Reset all per-call analysis state so stale data can never survive into a later turn.
        """
        self.target_player = -1
        self.target_player_expected_general_location = None
        self.friendly_team_id = -1
        self.target_team_id = -1
        self.anticipated_fog_armies = {}
        self.all_en_armies_distance_matrix = None
        self.pivot_distances_by_tile_map = {}
        self.all_pivots_distance_matrix = None
        self.friendly_army_dist_data = {}
        self.offensive_tile_team_matrix = None
        self.offensive_tile_army_source_matrix = None
        self.offensive_tile_army_value_matrix = None
        self.offensive_num_friendly_traversed_matrix = None
        self.offensive_num_target_traversed_matrix = None
        self.offensive_num_neutral_traversed_matrix = None
        self.offensive_tile_distance_matrix = None

    def _get_play_area_matrix(self) -> MapMatrixInterface[bool] | None:
        """
        Returns the play-area matrix used to scope fog candidate selection.
        """
        if OffenseAnalyzerPolicy.FOG_CANDIDATE_PLAY_AREA == 'extended':
            return self.board_analysis.extended_play_area_matrix
        return self.board_analysis.core_play_area_matrix

    def _is_valid_fog_candidate(self, tile: Tile) -> bool:
        """
        Determines whether an undiscovered tile is a plausible enemy fog army source.
        Mirrors the predicate used by BotTargeting.get_target_player_possible_general_location_tiles_sorted.
        """
        if tile.discovered or tile.isObstacle or tile.isGeneral:
            return False
        if not self.map.is_player_on_team_with(tile.player, self.target_player):
            return False
        if not self.army_tracker.valid_general_positions_by_player[self.target_player].raw[tile.tile_index]:
            return False
        return True

    def _build_anticipated_fog_armies(self, bot) -> None:
        """
        Section A: select up to 3 well-separated, friendly-side-close fog tiles as anticipated fog armies,
        include visible enemy general armies and the top 3 largest tracked enemy armies, and subtract
        tracked fog armies from anticipated fog sources within a deterministically chosen distance.
        """
        self.anticipated_fog_armies = {}
        if self.target_player == -1:
            return

        play_area_matrix = self._get_play_area_matrix()
        if play_area_matrix is None:
            if self.log_debug:
                logbook.warn('OffenseAnalyzer._build_anticipated_fog_armies: no play area matrix, aborting Section A')
            return

        # Candidate emergence values, starting with raw emergenceLocationMap values.
        candidate_emergence: dict[Tile, float] = {}
        for tile in self.map.get_all_tiles():
            if not play_area_matrix.raw[tile.tile_index]:
                continue
            if not self._is_valid_fog_candidate(tile):
                continue
            emergence = self.army_tracker.get_tile_emergence_for_player(tile, self.target_player)
            if emergence > 0:
                candidate_emergence[tile] = emergence

        # Also fold in recent explicit emergence locations from the opponent tracker so historical
        # emergence points survive even when the map's current top values have moved or decayed.
        for entry in self.opponent_tracker.get_last_attacked_from_locations(self.target_player, lastNRounds=3):
            if entry is None:
                continue
            amount, tile = entry
            if not play_area_matrix.raw[tile.tile_index]:
                continue
            if not self._is_valid_fog_candidate(tile):
                continue
            candidate_emergence[tile] = max(candidate_emergence.get(tile, 0.0), float(amount))

        # Build a friendly-side distance map for the closeness metric.
        friendly_dist_map = SearchUtils.build_distance_map_matrix(
            self.map,
            self.map.get_all_tiles_for_team(self.friendly_team_id),
        )

        # Select up to 3 sources. Prefer sources closest to the friendly side, using emergence
        # and tile_index as deterministic tie-breakers. Enforce a minimum separation by extending
        # a distance map from each selected source.
        selected_fog_sources: list[Tile] = []
        selected_separation_map: MapMatrixInterface[int] | None = None
        min_sep = OffenseAnalyzerPolicy.MIN_FOG_SOURCE_SEPARATION
        for tile in sorted(candidate_emergence.keys(), key=lambda t: (friendly_dist_map.raw[t.tile_index], -candidate_emergence[t], t.tile_index)):
            if len(selected_fog_sources) >= 3:
                break
            if selected_separation_map is not None and selected_separation_map.raw[tile.tile_index] < min_sep:
                continue
            selected_fog_sources.append(tile)
            if selected_separation_map is None:
                selected_separation_map = SearchUtils.build_distance_map_matrix(self.map, [tile])
            else:
                SearchUtils.extend_distance_map_matrix(self.map, [tile], selected_separation_map)

        # Determine the anticipated army value for each purple source from the opponent's immediate
        # fog risk, reduced by the path distance from that source to the predicted enemy general.
        predicted_general = self.target_player_expected_general_location
        city_spanning_tree = bot.friendly_city_spanning_tree
        city_spanning_tree_tile_count = 0 if city_spanning_tree is None else len(city_spanning_tree)
        immediate_fog_risk = self.opponent_tracker.get_immediate_fog_risk(self.target_player, city_spanning_tree_tile_count)[0]

        for tile in selected_fog_sources:
            if self.log_debug:
                logbook.info(f'OffenseAnalyzer anticipated fog source {tile} for p{self.target_player}')
            bot.viewInfo.add_targeted_tile(tile, TargetStyle.PURPLE, radiusReduction=-8)
            dist_matrix = self.map.distance_mapper.get_tile_dist_matrix(tile)
            if predicted_general is None:
                distance_to_general = 0
            else:
                distance_to_general = self.map.distance_mapper.get_distance_between(tile, predicted_general)
            anticipated_value = max(0.0, immediate_fog_risk - distance_to_general)
            self.anticipated_fog_armies[tile] = AnticipatedFogDistanceData(
                anticipated_army_value=anticipated_value,
                distance_matrix=dist_matrix,
            )

        # Include visible enemy general armies as concrete sources.
        visible_enemy_general = self.map.generals[self.target_player]
        if (
                visible_enemy_general is not None
                and visible_enemy_general.visible
                and visible_enemy_general.player == self.target_player
                and visible_enemy_general.army > 0
                and visible_enemy_general not in self.anticipated_fog_armies
        ):
            self.anticipated_fog_armies[visible_enemy_general] = AnticipatedFogDistanceData(
                anticipated_army_value=float(visible_enemy_general.army),
                distance_matrix=self.map.distance_mapper.get_tile_dist_matrix(visible_enemy_general),
            )

        # Keep the three largest tracked enemy armies as concrete sources.
        tracked_enemy_armies = [
            army for army in self.army_tracker.armies.values()
            if army.player == self.target_player
            or (army.player != -1 and self.map.is_player_on_team_with(army.player, self.target_player))
        ]
        tracked_enemy_armies.sort(key=lambda a: (-a.value, a.tile.tile_index))
        for army in tracked_enemy_armies[:3]:
            if army.tile in self.anticipated_fog_armies:
                continue
            self.anticipated_fog_armies[army.tile] = AnticipatedFogDistanceData(
                anticipated_army_value=float(army.value),
                distance_matrix=self.map.distance_mapper.get_tile_dist_matrix(army.tile),
            )

        # Subtract tracked fog armies from the matching selected purple source, using the nearest
        # selected source (tile_index tie-break) within the association distance.
        association_distance = OffenseAnalyzerPolicy.FOG_ARMY_ASSOCIATION_DISTANCE
        for army in tracked_enemy_armies[:3]:
            if army.tile.visible:
                continue
            nearest_source: Tile | None = None
            nearest_dist = 1000
            for source in selected_fog_sources:
                dist = self.anticipated_fog_armies[source].distance_matrix.raw[army.tile.tile_index]
                if dist > association_distance:
                    continue
                if nearest_source is None or dist < nearest_dist or (dist == nearest_dist and source.tile_index < nearest_source.tile_index):
                    nearest_source = source
                    nearest_dist = dist
            if nearest_source is not None:
                data = self.anticipated_fog_armies[nearest_source]
                data.anticipated_army_value = max(0.0, data.anticipated_army_value - army.value)

    def _build_all_en_armies_distance_matrix(self) -> None:
        """
        Aggregate all enemy army distance matrices into a single min-distance matrix.
        """
        if not self.anticipated_fog_armies:
            self.all_en_armies_distance_matrix = MapMatrix(self.map, 1000)
            return

        all_dist = MapMatrix(self.map, 1000)
        for data in self.anticipated_fog_armies.values():
            dist_matrix = data.distance_matrix
            for idx, dist in enumerate(dist_matrix.raw):
                if dist < all_dist.raw[idx]:
                    all_dist.raw[idx] = dist
        self.all_en_armies_distance_matrix = all_dist

    def _build_pivot_distances(self) -> None:
        """
        Section B: build per-pivot distance and reverse threat requirement matrices.
        Pivots are the target player's general and cities. The reverse threat matrix
        answers: starting at a tile, how much army is needed to reach this pivot while
        maintaining a real threat.
        """
        self.pivot_distances_by_tile_map = {}
        if self.target_player == -1:
            return

        target_player = self.map.players[self.target_player]
        pivot_tiles: list[Tile] = []
        for city in target_player.cities:
            if city is not None and city not in pivot_tiles:
                pivot_tiles.append(city)
        enemy_general = self.map.generals[self.target_player]
        if enemy_general is not None and enemy_general not in pivot_tiles:
            pivot_tiles.append(enemy_general)

        for pivot in pivot_tiles:
            dist_matrix = self.map.distance_mapper.get_tile_dist_matrix(pivot)
            army_needed = self._build_reverse_threat_matrix(pivot)
            self.pivot_distances_by_tile_map[pivot] = PivotDistanceData(
                distance_matrix=dist_matrix,
                army_needed_to_maintain_threat=army_needed,
            )

    def _build_reverse_threat_matrix(self, pivot: Tile) -> MapMatrixInterface[float]:
        """
        Reverse, target-outward search from a single pivot.  The matrix stores the
        minimum starting army required at each tile to reach the pivot while keeping
        the pivot under a real threat.
        """
        army_needed = MapMatrix(self.map, 1000.0)
        base = float(pivot.army + OffenseAnalyzerPolicy.REVERSE_THREAT_BASE_CAPTURE_COST)
        army_needed.raw[pivot.tile_index] = base

        # Use a simple queue and allow re-relaxation because friendly tiles reduce
        # the required army (negative edge weights). The graph is small; this is fine.
        queue = deque([pivot])
        best = {pivot.tile_index: base}

        while queue:
            current = queue.popleft()
            current_value = best[current.tile_index]
            current_depth = self.map.distance_mapper.get_distance_between(pivot, current)
            for nxt in current.movable:
                if nxt.isMountain or nxt.isNotPathable or nxt.isCostlyNeutral:
                    continue
                if not nxt.discovered and nxt.isUndiscoveredObstacle:
                    continue

                new_depth = current_depth + 1
                production = 1 if ((self.map.turn + new_depth) & 1) == 0 else 0
                if self.map.is_player_on_team_with(current.player, self.friendly_team_id):
                    cost = 1 - current.army
                else:
                    cost = current.army + 1
                new_value = current_value + cost + production

                # The pivot's own required capture cost is fixed; never let cycles through
                # friendly tiles reduce it below the base.  All other tiles floor at 0,
                # preventing negative cycles from large adjacent friendly armies.
                if nxt == pivot:
                    new_value = max(base, new_value)
                else:
                    new_value = max(0.0, new_value)

                if new_value < best.get(nxt.tile_index, 1000.0):
                    best[nxt.tile_index] = new_value
                    army_needed.raw[nxt.tile_index] = new_value
                    queue.append(nxt)

        return army_needed

    def _build_all_pivots_distance_matrix(self) -> None:
        """
        Aggregate all pivot distance matrices into a single min-distance matrix.
        """
        if not self.pivot_distances_by_tile_map:
            self.all_pivots_distance_matrix = MapMatrix(self.map, 1000)
            return

        all_dist = MapMatrix(self.map, 1000)
        for data in self.pivot_distances_by_tile_map.values():
            dist_matrix = data.distance_matrix
            for idx, dist in enumerate(dist_matrix.raw):
                if dist < all_dist.raw[idx]:
                    all_dist.raw[idx] = dist
        self.all_pivots_distance_matrix = all_dist

    def _build_friendly_army_dist(self) -> None:
        """
        Section C: for each friendly large army that is closer to an enemy pivot than to our own
        general, run a dedicated priority-queue route search and store the resulting matrices.
        """
        self.friendly_army_dist_data = {}
        if self.target_player == -1:
            return
        if self.all_pivots_distance_matrix is None:
            return
        if self.board_analysis.intergeneral_analysis is None:
            return

        pivot_dist = self.all_pivots_distance_matrix
        general_dist = self.board_analysis.intergeneral_analysis.aMap
        for source in self.board_analysis.largest_player_tiles:
            if pivot_dist.raw[source.tile_index] < general_dist.raw[source.tile_index]:
                self.friendly_army_dist_data[source] = self._build_friendly_army_dist_data(source)

    def _build_friendly_army_dist_data(self, source: Tile) -> FriendlyArmyDistData:
        """
        One priority-queue route search from a single friendly source.  Returns the distance,
        enemy-capture-count, and army-remaining matrices for that source.
        """
        dist_matrix = MapMatrix(self.map, 1000)
        captures_matrix = MapMatrix(self.map, 0)
        remaining_matrix = MapMatrix(self.map, 0)

        start_army = source.army - 1
        dist_matrix.raw[source.tile_index] = 0
        remaining_matrix.raw[source.tile_index] = start_army

        heap = [(0, 0, -start_army, source.tile_index, source)]
        settled = set()

        while heap:
            dist, neg_captures, neg_remaining, tile_idx, current = heapq.heappop(heap)
            if tile_idx in settled:
                continue
            settled.add(tile_idx)
            dist_matrix.raw[tile_idx] = dist
            captures_matrix.raw[tile_idx] = -neg_captures
            remaining_matrix.raw[tile_idx] = -neg_remaining
            # do not continue from a tile where the moving army has been exhausted
            if -neg_remaining <= 0:
                continue
            for nxt in current.movable:
                if nxt.isMountain or nxt.isNotPathable or nxt.isCostlyNeutral:
                    continue
                if self.map.is_player_on_team_with(nxt.player, self.friendly_team_id):
                    new_remaining = -neg_remaining + nxt.army - 1
                else:
                    new_remaining = -neg_remaining - (nxt.army + 1)
                if new_remaining < 0:
                    continue
                new_captures = -neg_captures
                if self.map.is_player_on_team_with(nxt.player, self.target_team_id) and nxt.player != -1:
                    new_captures += 1
                new_dist = dist + 1
                heapq.heappush(heap, (new_dist, -new_captures, -new_remaining, nxt.tile_index, nxt))

        return FriendlyArmyDistData(
            distance_matrix=dist_matrix,
            enemy_capture_count_matrix=captures_matrix,
            army_remaining_matrix=remaining_matrix,
        )

    def _build_collective_offensive_space(
            self,
            seeds: dict[Tile, tuple[int, float]] | None = None,
            contested_tiles: set[Tile] | None = None,
            trailing_tiles: set[Tile] | None = None,
    ) -> MapMatrixInterface[int]:
        """
        Section D: search from both teams' army seeds and record first-arrival
        route data. A tile is contested if the other team can be on it or one
        move away by the first arrival (or the first move for a starting stack).
        Explicit seeds limit the live search to the stacks in the matchup. Return
        their earliest enemy contact at each tile (on it or one legal map edge away).
        When contested_tiles is provided, every tile reset to unreached by the
        contested check is added to it for viewer overlay rendering.
        """
        self.offensive_tile_team_matrix = MapMatrix(self.map, -1)
        self.offensive_tile_army_source_matrix = MapMatrix(self.map, None)
        self.offensive_tile_army_value_matrix = MapMatrix(self.map, 0.0)
        self.offensive_num_friendly_traversed_matrix = MapMatrix(self.map, 0)
        self.offensive_num_target_traversed_matrix = MapMatrix(self.map, 0)
        self.offensive_num_neutral_traversed_matrix = MapMatrix(self.map, 0)
        self.offensive_tile_distance_matrix = MapMatrix(self.map, 1000)

        if seeds is None:
            seeds = {}

            for source in self.friendly_army_dist_data.keys():
                seeds[source] = (self.friendly_team_id, float(source.army - 1))

            for tile, data in self.anticipated_fog_armies.items():
                if tile in seeds:
                    continue
                seeds[tile] = (self.target_team_id, data.anticipated_army_value)

            visible_enemy_general = self.map.generals[self.target_player]
            if (
                    visible_enemy_general is not None
                    and visible_enemy_general.visible
                    and visible_enemy_general.player == self.target_player
                    and visible_enemy_general.army > 0
            ):
                seeds[visible_enemy_general] = (self.target_team_id, float(visible_enemy_general.army))

            tracked_enemy_armies = [
                army for army in self.army_tracker.armies.values()
                if army.player == self.target_player
                or (army.player != -1 and self.map.is_player_on_team_with(army.player, self.target_player))
            ]
            tracked_enemy_armies.sort(key=lambda a: (-a.value, a.tile.tile_index))
            for army in tracked_enemy_armies[:3]:
                seeds[army.tile] = (self.target_team_id, float(army.value))

        heap: list[CollectiveState] = []
        unreached = len(self.map.tiles_by_index) + 1
        arrival_by_team: dict[int, list[int]] = {
            self.friendly_team_id: [unreached] * len(self.map.tiles_by_index),
            self.target_team_id: [unreached] * len(self.map.tiles_by_index),
        }

        for tile, (team_id, army_value) in seeds.items():
            state = CollectiveState(
                current_tile=tile,
                original_team_id=team_id,
                source_tile=tile,
                distance=0,
                army_remaining=army_value,
                neutral_tiles_captured=0,
                target_player_tiles_traversed=0,
                friendly_tiles_traversed=0,
                neutral_tiles_traversed=0,
            )
            heapq.heappush(heap, state)

        while heap:
            state = heapq.heappop(heap)
            tile_idx = state.current_tile.tile_index
            # UnitTests/test_OffenseAnalyzer.py: test_turn_188_frontier_contests_same_tile_arrivals
            # and test_turn_188_frontier_contests_adjacent_arrivals. Each team must
            # keep expanding through the frontier even if the other team arrived first.
            team_arrivals = arrival_by_team[state.original_team_id]
            if team_arrivals[tile_idx] != unreached:
                continue
            team_arrivals[tile_idx] = state.distance

            if self.offensive_tile_team_matrix.raw[tile_idx] == -1:
                self.offensive_tile_distance_matrix.raw[tile_idx] = state.distance
                self.offensive_tile_team_matrix.raw[tile_idx] = state.original_team_id
                self.offensive_tile_army_source_matrix.raw[tile_idx] = state.source_tile.tile_index
                self.offensive_tile_army_value_matrix.raw[tile_idx] = state.army_remaining
                self.offensive_num_friendly_traversed_matrix.raw[tile_idx] = state.friendly_tiles_traversed
                self.offensive_num_target_traversed_matrix.raw[tile_idx] = state.target_player_tiles_traversed
                self.offensive_num_neutral_traversed_matrix.raw[tile_idx] = state.neutral_tiles_traversed

            if state.army_remaining <= 0:
                continue

            for nxt in state.current_tile.movable:
                if nxt.isMountain or nxt.isNotPathable or nxt.isCostlyNeutral:
                    continue
                if not nxt.discovered and nxt.isUndiscoveredObstacle:
                    continue

                is_same_team = nxt.player != -1 and self.map.is_player_on_team(nxt.player, state.original_team_id)
                if is_same_team:
                    new_army_remaining = state.army_remaining + nxt.army - 1
                else:
                    new_army_remaining = state.army_remaining - (nxt.army + 1)
                if new_army_remaining < 0:
                    continue

                new_friendly = state.friendly_tiles_traversed
                new_target = state.target_player_tiles_traversed
                new_neutral = state.neutral_tiles_traversed
                new_neutral_captured = state.neutral_tiles_captured

                if nxt.player == -1:
                    new_neutral += 1
                    new_neutral_captured += 1
                elif self.map.is_player_on_team(nxt.player, self.friendly_team_id):
                    if not OffenseAnalyzerPolicy.FRIENDLY_COUNTER_USE_PLAYER_ONLY or nxt.player == self.map.player_index:
                        new_friendly += 1
                elif nxt.player == self.target_player:
                    new_target += 1

                new_state = CollectiveState(
                    current_tile=nxt,
                    original_team_id=state.original_team_id,
                    source_tile=state.source_tile,
                    distance=state.distance + 1,
                    army_remaining=new_army_remaining,
                    neutral_tiles_captured=new_neutral_captured,
                    target_player_tiles_traversed=new_target,
                    friendly_tiles_traversed=new_friendly,
                    neutral_tiles_traversed=new_neutral,
                )
                heapq.heappush(heap, new_state)

        enemy_arrivals = arrival_by_team[self.target_team_id]
        enemy_contact_turns = MapMatrix(self.map, unreached)
        for tile in self.map.tiles_by_index:
            tile_idx = tile.tile_index
            enemy_contact_turns.raw[tile_idx] = min(
                enemy_arrivals[tile_idx],
                min((enemy_arrivals[adj.tile_index] for adj in tile.movable), default=unreached),
            )
            team = self.offensive_tile_team_matrix.raw[tile_idx]
            if team == -1:
                continue
            opposing_team = self.target_team_id if team == self.friendly_team_id else self.friendly_team_id
            opposing_arrivals = arrival_by_team[opposing_team]
            # Distance-zero stacks can be threatened on the first move.
            contact_turn = max(1, self.offensive_tile_distance_matrix.raw[tile_idx])
            if team == self.friendly_team_id:
                contested = enemy_contact_turns.raw[tile_idx] <= contact_turn
            else:
                contested = opposing_arrivals[tile_idx] <= contact_turn or any(
                    opposing_arrivals[adj.tile_index] <= contact_turn for adj in tile.movable)
            if contested:
                if (trailing_tiles is not None and team == self.friendly_team_id
                        and self.offensive_tile_distance_matrix.raw[tile_idx] > 0
                        and enemy_contact_turns.raw[tile_idx] == contact_turn
                        and enemy_arrivals[tile_idx] > contact_turn):
                    trailing_tiles.add(tile)
                if contested_tiles is not None:
                    contested_tiles.add(tile)
                self.offensive_tile_team_matrix.raw[tile_idx] = -1
                self.offensive_tile_army_source_matrix.raw[tile_idx] = None
        return enemy_contact_turns

    def _build_stage_one_interception_paths(self) -> list[OffensiveThreatOptionInfo]:
        """
        Section E: run an independent max-path-per-distance search for each friendly large
        army and produce stage-one OffensiveThreatOptionInfo objects.  A path may enter the
        first enemy-controlled or tied collective-space tile but cannot continue beyond it.
        """
        options: list[OffensiveThreatOptionInfo] = []

        if not self.friendly_army_dist_data or not self.pivot_distances_by_tile_map:
            return options

        if (
                self.offensive_tile_team_matrix is None
                or self.offensive_num_target_traversed_matrix is None
                or self.offensive_num_neutral_traversed_matrix is None
                or self.all_en_armies_distance_matrix is None
                or self.all_pivots_distance_matrix is None
        ):
            return options

        max_depth = 20
        max_iterations = 1000
        pivot_data_list = list(self.pivot_distances_by_tile_map.values())

        for source in self.friendly_army_dist_data.keys():
            start_pivot, start_needed = self._stage_one_select_viable_pivot(source, source.army - 1, pivot_data_list)
            if start_pivot is None:
                continue

            start_state = StageOneState(
                current_tile=source,
                previous_tile=None,
                source_tile=source,
                distance_from_start=0,
                friendly_army_remaining=float(source.army - 1),
                target_player_tiles_traversed=0,
                neutral_tiles_traversed=0,
                pivot_tile=start_pivot,
                parent=None,
            )

            heap: list[tuple[tuple, int, StageOneState]] = []
            heapq.heappush(heap, (self._stage_one_priority_tuple(start_state), id(start_state), start_state))

            best_by_distance: dict[int, tuple[tuple[float, float], OffensiveThreatOptionInfo]] = {}
            iterations = 0

            while heap and iterations < max_iterations:
                iterations += 1
                _, _, state = heapq.heappop(heap)
                current_team = self.offensive_tile_team_matrix.raw[state.current_tile.tile_index]

                # A contested launch tile is not itself a move to the frontier.
                if state.parent is not None and current_team != self.friendly_team_id:
                    value_tuple = self._stage_one_value_tuple(state)
                    if value_tuple is not None:
                        dist = state.distance_from_start
                        existing = best_by_distance.get(dist)
                        if existing is None or value_tuple > existing[0]:
                            best_by_distance[dist] = (value_tuple, self._stage_one_option_from_state(state))
                    continue

                if state.distance_from_start >= max_depth:
                    continue

                for nxt in state.current_tile.movable:
                    if nxt.isMountain or nxt.isNotPathable or nxt.isCostlyNeutral:
                        continue
                    if not nxt.discovered and nxt.isUndiscoveredObstacle:
                        continue

                    is_same_team = nxt.player != -1 and self.map.is_player_on_team_with(nxt.player, self.friendly_team_id)
                    if is_same_team:
                        new_remaining = state.friendly_army_remaining + nxt.army - 1
                    else:
                        new_remaining = state.friendly_army_remaining - (nxt.army + 1)
                    if new_remaining < 0:
                        continue

                    new_target = state.target_player_tiles_traversed
                    new_neutral = state.neutral_tiles_traversed
                    if nxt.player == -1:
                        new_neutral += 1
                    elif nxt.player == self.target_player:
                        new_target += 1

                    pivot, needed = self._stage_one_select_viable_pivot(nxt, new_remaining, pivot_data_list)
                    if pivot is None:
                        continue

                    new_state = StageOneState(
                        current_tile=nxt,
                        previous_tile=state.current_tile,
                        source_tile=source,
                        distance_from_start=state.distance_from_start + 1,
                        friendly_army_remaining=new_remaining,
                        target_player_tiles_traversed=new_target,
                        neutral_tiles_traversed=new_neutral,
                        pivot_tile=pivot,
                        parent=state,
                    )
                    heapq.heappush(heap, (self._stage_one_priority_tuple(new_state), id(new_state), new_state))

            options.extend(option for _, option in best_by_distance.values())

        return self._stage_one_deduplicate_options(options)

    def _stage_one_select_viable_pivot(
            self,
            tile: Tile,
            army_remaining: float,
            pivot_data_list: list[PivotDistanceData],
    ) -> tuple[Tile | None, float]:
        """
        Return the pivot with the lowest army-needed-to-maintain-threat at the given tile
        that is still within the remaining army.  If none, return (None, 1000.0).
        """
        best_pivot: Tile | None = None
        best_needed = 1000.0
        for data in pivot_data_list:
            needed = data.army_needed_to_maintain_threat.raw[tile.tile_index]
            if needed < best_needed:
                best_needed = needed
                best_pivot = data.distance_matrix  # placeholder; replaced below
                # Find the pivot tile associated with this distance matrix.
                for pivot, pivot_data in self.pivot_distances_by_tile_map.items():
                    if pivot_data is data:
                        best_pivot = pivot
                        break

        if best_pivot is None or best_needed > army_remaining:
            return None, best_needed
        return best_pivot, best_needed

    def _stage_one_priority_tuple(self, state: StageOneState) -> tuple:
        return (
            state.distance_from_start,
            self.all_pivots_distance_matrix.raw[state.current_tile.tile_index],
            -state.target_player_tiles_traversed,
            -state.friendly_army_remaining,
            state.source_tile.tile_index,
            state.current_tile.tile_index,
        )

    def _stage_one_value_tuple(self, state: StageOneState) -> tuple[float, float] | None:
        """
        Compute the comparable value for a non-friendly endpoint.  Returns None if the
        endpoint has no concrete target-team enemy context.
        """
        current_team = self.offensive_tile_team_matrix.raw[state.current_tile.tile_index]
        if current_team == self.friendly_team_id:
            return None

        enemy_context = self._stage_one_select_enemy_context_tile(state.current_tile)
        if enemy_context is None:
            return None

        enemy_forced_damage = (
            2 * self.offensive_num_target_traversed_matrix.raw[enemy_context.tile_index]
            + self.offensive_num_neutral_traversed_matrix.raw[enemy_context.tile_index]
        )
        friendly_pressure = (
            2 * state.target_player_tiles_traversed
            + state.neutral_tiles_traversed
        )
        stage_one_econ_value = enemy_forced_damage + friendly_pressure
        return stage_one_econ_value, state.friendly_army_remaining

    def _stage_one_select_enemy_context_tile(self, current: Tile) -> Tile | None:
        """
        For a target-owned endpoint, the context is the endpoint itself.  For a tied
        endpoint, choose the target-team movable with the lowest all_en_armies_distance
        value, using tile_index as the tie-breaker.
        """
        current_team = self.offensive_tile_team_matrix.raw[current.tile_index]
        if current_team == self.target_team_id:
            return current

        if current_team != -1:
            return None

        best: Tile | None = None
        best_dist = 1000
        for nxt in current.movable:
            if nxt.isMountain or nxt.isNotPathable or nxt.isCostlyNeutral:
                continue
            if self.offensive_tile_team_matrix.raw[nxt.tile_index] != self.target_team_id:
                continue
            dist = self.all_en_armies_distance_matrix.raw[nxt.tile_index]
            if dist < best_dist or (dist == best_dist and nxt.tile_index < best.tile_index):
                best_dist = dist
                best = nxt
        return best

    def _stage_one_option_from_state(self, state: StageOneState) -> OffensiveThreatOptionInfo:
        """
        Reconstruct the path from the source to the current state and wrap it in an
        OffensiveThreatOptionInfo with stage-one economic metadata.
        """
        tiles: list[Tile] = []
        s: StageOneState | None = state
        while s is not None:
            tiles.append(s.current_tile)
            s = s.parent
        tiles.reverse()

        path = Path(armyRemaining=state.friendly_army_remaining)
        path.add_start(tiles[0])
        for tile in tiles[1:]:
            path.add_next(tile)

        enemy_context = self._stage_one_select_enemy_context_tile(state.current_tile)
        if enemy_context is None:
            enemy_forced_damage = 0.0
        else:
            enemy_forced_damage = (
                2 * self.offensive_num_target_traversed_matrix.raw[enemy_context.tile_index]
                + self.offensive_num_neutral_traversed_matrix.raw[enemy_context.tile_index]
            )
        friendly_pressure = (
            2 * state.target_player_tiles_traversed
            + state.neutral_tiles_traversed
        )
        path.econValue = friendly_pressure

        return OffensiveThreatOptionInfo(
            path=path,
            chance_of_interception=0.0,
            forced_army_info_by_tile_index={},
            damage_prevented=enemy_forced_damage,
            is_kill_threat=False,
            is_city_threat=False,
            forcing_turns=0,
            target_pivot_tile=state.pivot_tile,
        )

    def _stage_one_deduplicate_options(self, options: list[OffensiveThreatOptionInfo]) -> list[OffensiveThreatOptionInfo]:
        """
        Deduplicate options by source tile, endpoint tile, selected pivot, and path tile
        sequence.  Retain the higher economic value, then the higher endpoint army.
        """
        best: dict[tuple[int, int, int, tuple[int, ...]], OffensiveThreatOptionInfo] = {}
        for option in options:
            if option.path.start is None or option.path.tail is None:
                continue
            source = option.path.tileList[0]
            endpoint = option.path.tail.tile
            pivot = option.target_pivot_tile
            path_key = tuple(t.tile_index for t in option.path.tileList)
            key = (source.tile_index, endpoint.tile_index, pivot.tile_index, path_key)
            existing = best.get(key)
            if existing is None or (option.econValue, option.path.value) > (existing.econValue, existing.path.value):
                best[key] = option
        return list(best.values())
