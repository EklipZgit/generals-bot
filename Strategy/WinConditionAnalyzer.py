import logbook
import time
import typing
from dataclasses import dataclass
from enum import Enum

import DebugHelper
import BotModules as BM
import Gather
import SearchUtils
from BehaviorAlgorithms.IterativeExpansion import ITERATIVE_EXPANSION_EN_CAP_VAL
from BoardAnalyzer import BoardAnalyzer
from CityAnalyzer import CityAnalyzer
from Models import GatherTreeNode
from MapMatrix import TileSet
from Gather import GatherCapturePlan
from Path import Path
from PerformanceTimer import PerformanceTimer
from StrategyModels.ExpansionPotential import ExpansionPotential
from Territory import TerritoryClassifier
from .AnticipatedAllIn import EnemyAllInWave
from .CityContestationSafety import get_predicted_city_army_reserve, get_safe_predicted_city_approaches
from .OpponentTracker import OpponentTracker
from .RoundProjection import project_round_outcome
from base.client.map import MapBase, Tile


class WinCondition(Enum):
    WinOnEconomy = 0
    KillAllIn = 1
    DefendEconomicLead = 2
    DefendContestedFriendlyCity = 3
    ContestEnemyCity = 4


@dataclass(slots=True)
class CityOwnershipTransfer:
    player: int
    turn: int
    army: int

    def serialize(self) -> str:
        return f'{self.player}:{self.turn}:{self.army}'

    @staticmethod
    def deserialize(data: str) -> CityOwnershipTransfer:
        player_raw, turn_raw, army_raw = data.split(':')
        return CityOwnershipTransfer(int(player_raw), int(turn_raw), int(army_raw))


@dataclass(slots=True)
class RecaptureLine:
    """
    A connected chain of enemy-believed tiles that are all closer to our general than to the
    enemy general (per intergeneral_analysis aMap/bMap) and are NOT near the predicted inbound
    enemy attack path. Detected only on army bonus turns and persisted unchanged until the next
    army bonus turn: the enemy attacks down the corridor with their largest tiles, so lines of
    small tiles off that corridor will not be reinforced/weaponized this round and should be
    recaptured out to at least the intergeneral midpoint (the closer-to-us portion) before
    round end. Tiles are ordered nearest-to-our-general first.
    """
    tiles: typing.List[Tile]

    def serialize(self) -> str:
        return ';'.join(f'{t.x},{t.y}' for t in self.tiles)

    @staticmethod
    def deserialize(map: MapBase, data: str) -> 'RecaptureLine':
        tiles: typing.List[Tile] = []
        for pair in data.split(';'):
            if not pair:
                continue
            x_raw, y_raw = pair.split(',')
            tiles.append(map.GetTile(int(x_raw), int(y_raw)))
        return RecaptureLine(tiles)


class WinConditionAnalyzer(object):
    EXPECT_TO_USE_ALL_ARMY_THIS_ROUND_KEY: str = 'wca_expect_to_use_all_army_this_round'
    ALL_ARMY_USE_ROUND_START_STANDING_ARMY_THRESHOLD: int = 50

    def __init__(
            self,
            map: MapBase,
            opponentTracker: OpponentTracker,
            cityAnalyzer: CityAnalyzer,
            territories: TerritoryClassifier,
            boardAnalyzer: BoardAnalyzer
    ):
        self.map: MapBase = map
        self.opponent_tracker: OpponentTracker = opponentTracker
        self.city_analyzer: CityAnalyzer = cityAnalyzer
        self.territories: TerritoryClassifier = territories
        self.board_analysis: BoardAnalyzer = boardAnalyzer
        self.viable_win_conditions: typing.Set[WinCondition] = set()
        self.last_viable_win_conditions: typing.Set[WinCondition] = set()
        self.is_contesting_cities: bool = False
        self.target_player: int = -1
        self.target_player_location: Tile = map.GetTile(0, 0)
        self.best_target_player_attack_target: Tile | None = self.target_player_location
        self.recommended_offense_plan_turns: int = 0
        self.recommended_city_defense_plan_turns: int = 0
        self.our_best_attack_plan: GatherCapturePlan | None = None
        self.our_best_attack_plan_turn: int = -1
        self.all_in_plan: Path | None = None
        self.projected_loss_all_in_active: bool = False
        self.projected_loss_all_in_target: Tile | None = None
        # BotGeneralSafety publishes the current anticipated enemy all-in wave
        # forecasts here for viewer/analysis; () while the feature is off or no
        # episode is live. Never repurposed into win-condition decisions.
        self.anticipated_all_in_waves: tuple[EnemyAllInWave, ...] = ()
        self._verbose_logging_enabled: bool = DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE

        self.contestable_city_offense_plans: typing.Dict[Tile, GatherCapturePlan | None] = {}
        self.city_contestation_history: typing.Dict[Tile, typing.List[CityOwnershipTransfer]] = {}

        self.most_forward_defense_city: Tile | None = None
        self.contestable_cities: typing.Set[Tile] = set()
        """Cities that are easy to attack that we should consider attacking."""
        self.defend_cities: typing.Set[Tile] = set()
        """Cities we own who are very likely to be attacked and should be defended."""

        self.recapture_lines: typing.List[RecaptureLine] = []
        """
        Enemy tile lines (closer to us than to the enemy general, off the predicted inbound
        enemy attack corridor) that should be freely recapturable this round. ONLY recomputed
        on army bonus turns; persists unchanged until the next army bonus turn and round-trips
        through txtmap serialization so resumes keep the same round plan.
        """

        self.expect_to_use_all_army_this_round: bool = False
        """
        Round-pinned expectation that the board is small enough for us to spend essentially
        all standing army before round end. Currently snapshotted at each round boundary from
        whether our standing army is below 50; intentionally not yet consumed by move planning.
        """

        # Basic defense against general stats
        self.basic_defense_general_moves: int = 0
        """Number of moves from our general to closest flank fog point (defense horizon)."""
        self.basic_defense_general_turns: int = 0
        """Number of turns used to gather that defense army."""
        self.basic_defense_general_army: int = 0
        """Amount of army we're able to gather on the main inbound defensive spanning tree in basic_defense_general_moves moves."""
        self.basic_defense_general_tiles: typing.Set[Tile] = set()
        """Tiles necessary for that defensive gather against general."""

        # Basic defense against forward spanning tree stats
        self.basic_defense_forward_moves: int = 0
        """Number of moves for forward defense horizon."""
        self.basic_defense_forward_turns: int = 0
        """Number of turns used to gather forward defense army."""
        self.basic_defense_forward_army: int = 0
        """Amount of army we're able to gather on the forward defensive spanning tree."""
        self.basic_defense_forward_tiles: typing.Set[Tile] = set()
        """Tiles necessary for that defensive gather on forward spanning tree."""

        self.info = logbook.info
        """Replace with a different logger for core messages to be output somewhere other than just logbook"""

    def record_city_capture(self, city: Tile, player: int, turn: int | None = None, army: int | None = None):
        if not city.isCity:
            return

        if turn is None:
            turn = self.map.turn
        if army is None:
            army = city.army

        history = self.city_contestation_history.setdefault(city, [])
        if len(history) > 0:
            previous = history[-1]
            if previous.player == player and previous.turn == turn and previous.army == army:
                return

        history.append(CityOwnershipTransfer(player=player, turn=turn, army=army))

    def get_city_contestation_count(self, city: Tile, within_last_turns: int | None = None) -> int:
        history = self.city_contestation_history.get(city, [])
        if within_last_turns is None:
            return len(history)

        cutoff = self.map.turn - within_last_turns
        return len([entry for entry in history if entry.turn > cutoff])

    def was_city_recently_contested(self, city: Tile, capture_cutoff_ago_turns: int = 20) -> bool:
        history = self.city_contestation_history.get(city, [])
        if len(history) == 0:
            return False

        return history[-1].turn > self.map.turn - capture_cutoff_ago_turns

    def dump_city_contestation_history(self) -> typing.List[str]:
        data: typing.List[str] = []
        for city, history in sorted(self.city_contestation_history.items(), key=lambda kvp: (kvp[0].x, kvp[0].y)):
            if len(history) == 0:
                continue
            serialized = '|'.join(entry.serialize() for entry in history)
            data.append(f'ot_city_{city.x}_{city.y}={serialized}')
        return data

    def dump_projected_loss_all_in_state(self) -> typing.List[str]:
        data: typing.List[str] = [f'wca_projected_loss_all_in_active={self.projected_loss_all_in_active}']
        if self.projected_loss_all_in_target is not None:
            data.append(f'wca_projected_loss_all_in_target={self.projected_loss_all_in_target.x},{self.projected_loss_all_in_target.y}')
        return data

    def load_city_contestation_history_from_map_data(self, data: typing.Dict[str, str]):
        self.city_contestation_history = {}
        prefix = 'ot_city_'
        for key, value in data.items():
            if not key.startswith(prefix):
                continue

            coords_raw = key[len(prefix):]
            x_raw, y_raw = coords_raw.split('_')
            city = self.map.GetTile(int(x_raw), int(y_raw))
            entries: typing.List[CityOwnershipTransfer] = []
            if value:
                entries = [CityOwnershipTransfer.deserialize(entry) for entry in value.split('|') if entry]
            self.city_contestation_history[city] = entries

    def load_projected_loss_all_in_state_from_map_data(self, data: typing.Dict[str, str]):
        if 'wca_projected_loss_all_in_active' in data:
            self.projected_loss_all_in_active = data['wca_projected_loss_all_in_active'].lower().strip() == 'true'
        if 'wca_projected_loss_all_in_target' in data:
            x_raw, y_raw = data['wca_projected_loss_all_in_target'].split(',')
            self.projected_loss_all_in_target = self.map.GetTile(int(x_raw), int(y_raw))

    def dump_recapture_lines(self) -> typing.List[str]:
        """Serialize the round-pinned recapture lines; see load_recapture_lines_from_map_data."""
        if len(self.recapture_lines) == 0:
            return []
        serialized = '|'.join(line.serialize() for line in self.recapture_lines)
        return [f'wca_recapture_lines={serialized}']

    def load_recapture_lines_from_map_data(self, data: typing.Dict[str, str]):
        # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_detect_recapture_lines_at_round_start
        # + Tests/test_Expansion.py::ExpansionTests.test_should_flow_toward_enemy_chain_not_gather_off_attack_line:
        # the lines are round-pinned state (recomputed only on army bonus turns), so a resume
        # mid-round must restore the exact same lines rather than dropping the round plan or
        # recomputing from a partially-played board. Missing key in old fixtures just means no lines.
        self.recapture_lines = []
        if 'wca_recapture_lines' not in data:
            return
        raw = data['wca_recapture_lines']
        if not raw:
            return
        self.recapture_lines = [RecaptureLine.deserialize(self.map, lineRaw) for lineRaw in raw.split('|') if lineRaw]

    def dump_expect_to_use_all_army_this_round(self) -> typing.List[str]:
        """Serialize the round-pinned all-army-use expectation for txtmap continuation."""
        return [f'{WinConditionAnalyzer.EXPECT_TO_USE_ALL_ARMY_THIS_ROUND_KEY}={self.expect_to_use_all_army_this_round}']

    def load_expect_to_use_all_army_this_round_from_map_data(self, data: typing.Dict[str, str]) -> None:
        """
        Restore the round-pinned all-army-use expectation. Legacy txtmaps predate the key;
        because early-round boards are the ones where the bot can plausibly spend all army
        before round end, test resumes before turn 150 backfill it to True. Later legacy
        resumes leave the current/default value alone rather than inventing round-start state.
        """
        key = WinConditionAnalyzer.EXPECT_TO_USE_ALL_ARMY_THIS_ROUND_KEY
        if key in data:
            self.expect_to_use_all_army_this_round = data[key].lower().strip() == 'true'
            return
        # UnitTests/test_WinConditionArmyUseExpectation.py::WinConditionArmyUseExpectationTests.test_legacy_txtmap_backfills_true_before_turn_150:
        # old continuation fixtures lack this state but almost all pre-150 test scenarios are
        # small-board rounds whose army can be fully committed, so backfill the early-game case.
        if self.map.resume_data_is_txtmap and self.map.turn < 150:
            self.expect_to_use_all_army_this_round = True

    def _update_expect_to_use_all_army_this_round(self) -> None:
        """
        Snapshot the all-army-use expectation once per round. The 50-standing-army cutoff is
        the user's small-board heuristic: below it, leaf/expansion planning should expect to be
        able to commit essentially every army before the round ends.
        """
        if not self.map.is_army_bonus_turn:
            return
        player = self.map.players[self.map.player_index]
        self.expect_to_use_all_army_this_round = (
            player.standingArmy < WinConditionAnalyzer.ALL_ARMY_USE_ROUND_START_STANDING_ARMY_THRESHOLD)

    def update_recapture_lines(self, enemyAttackPath: Path | None, perfTimer: PerformanceTimer) -> None:
        """
        Army-bonus-turn-only recapture-line detection. On every other turn this is a no-op and
        the existing lines persist unchanged, because the question "which enemy lines will they
        NOT attack down this round" is a round-planning decision, not a per-turn one.
        """
        if not self.map.is_army_bonus_turn:
            return
        with perfTimer.begin_move_event('WCA recapture line detection'):
            self.recapture_lines = self._detect_recapture_lines(enemyAttackPath)
            if len(self.recapture_lines) > 0:
                lineStrs = [' / '.join(f'{t.x},{t.y}' for t in line.tiles) for line in self.recapture_lines]
                self.info(f'WCA_RECAPTURE_LINES turn={self.map.turn} detected {len(self.recapture_lines)} lines: ' + '  ||  '.join(lineStrs))
            else:
                logbook.info(f'WCA_RECAPTURE_LINES turn={self.map.turn} no recapture lines detected')

    def _detect_recapture_lines(self, enemyAttackPath: Path | None) -> typing.List[RecaptureLine]:
        """
        Find lines of enemy-believed tiles that are closer to our general than to the enemy
        general and are not near the predicted inbound enemy attack corridor.

        The doctrine (see ECONOMY_README gather-vs-expand efficiency): the enemy attacks down
        the corridor with their largest tiles, because attacking through 1s/2s is move-negative.
        A line of small enemy tiles off that corridor therefore will not be weaponized against
        us this round, so every tile on it out to the intergeneral midpoint is a free recapture
        we should plan to take before round end (each one is a double round-end income swing:
        +1 tile for us, -1 tile for them).
        """
        ig = self.board_analysis.intergeneral_analysis
        if ig is None or self.target_player == -1:
            return []

        # Build the corridor exclusion zone: tiles within CORRIDOR distance of the predicted
        # inbound enemy attack path are contested (enemy army flowing down the path can peel
        # off into them), so they are not free recaptures. Fall back to the shortest
        # intergeneral corridor when no attack path prediction exists.
        corridorSeedTiles: typing.List[Tile] = []
        if enemyAttackPath is not None and enemyAttackPath.length > 0:
            corridorSeedTiles = list(enemyAttackPath.tileSet)
        elif ig.shortestPathWay is not None and len(ig.shortestPathWay.tiles) > 0:
            corridorSeedTiles = list(ig.shortestPathWay.tiles)
        if len(corridorSeedTiles) == 0:
            return []
        corridorDistances = SearchUtils.build_distance_map_matrix(self.map, corridorSeedTiles)

        enemyTeam = self.map.team_ids_by_player_index[self.target_player]
        exclusionDistance = 2
        candidates: typing.Set[Tile] = set()
        for tile in self.map.pathable_tiles:
            if tile.player == -1 or self.map.team_ids_by_player_index[tile.player] != enemyTeam:
                continue
            aDist = ig.aMap.raw[tile.tile_index]
            bDist = ig.bMap.raw[tile.tile_index]
            if aDist >= bDist:
                # not closer to us than to the enemy general; not ours to recapture this round
                continue
            if corridorDistances.raw[tile.tile_index] <= exclusionDistance:
                continue
            candidates.add(tile)

        if len(candidates) == 0:
            return []

        # Group candidates into connected lines via 4-adjacency through other candidates.
        lines: typing.List[RecaptureLine] = []
        remaining: typing.Set[Tile] = set(candidates)
        while len(remaining) > 0:
            seed = next(iter(remaining))
            component: typing.List[Tile] = []
            queue: typing.List[Tile] = [seed]
            remaining.discard(seed)
            while len(queue) > 0:
                cur = queue.pop()
                component.append(cur)
                for adj in cur.adjacents:
                    if adj in remaining:
                        remaining.discard(adj)
                        queue.append(adj)
            # order nearest-to-our-general first; this is the direction recapture executes in
            component.sort(key=lambda t: (ig.aMap.raw[t.tile_index], t.tile_index))
            lines.append(RecaptureLine(component))

        # longest lines first so the most consequential recapture plans render/log first
        lines.sort(key=lambda line: len(line.tiles), reverse=True)
        return lines

    def _refresh_verbose_logging_enabled(self):
        self._verbose_logging_enabled = DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE

    @staticmethod
    def _format_attack_debug_tiles(tiles: typing.Iterable[Tile]) -> str:
        return ' | '.join(sorted([f'{t.x},{t.y}:p{t.player}:a{t.army}:vis{t.visible}:disc{t.discovered}' for t in tiles]))

    def analyze(
            self,
            targetPlayer: int,
            targetPlayerExpectedGeneralLocation: Tile,
            perfTimer: PerformanceTimer,
            enemyAttackPath: Path | None = None,
            validGeneralPositions: typing.Sequence[Tile] | None = None):
        with perfTimer.begin_move_event('WCA setup'):
            self._refresh_verbose_logging_enabled()
            self.last_viable_win_conditions = self.viable_win_conditions
            self.viable_win_conditions = set()

            self.contestable_cities = set()
            self.defend_cities = set()

            self.target_player = targetPlayer
            self.target_player_location: Tile = targetPlayerExpectedGeneralLocation
            self.best_target_player_attack_target = self.target_player_location

            # UnitTests/test_WinConditionArmyUseExpectation.py::WinConditionArmyUseExpectationTests.test_round_start_threshold_tracks_less_than_50_standing_army:
            # this is round-start state even when there is no target yet, so refresh it inside
            # setup before the targetless early return below.
            self._update_expect_to_use_all_army_this_round()

        if self.target_player == -1:
            self.viable_win_conditions.add(WinCondition.WinOnEconomy)
            return

        # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_detect_recapture_lines_at_round_start:
        # round-start-only detection of enemy lines the enemy will not attack down this round;
        # no-op on all non-army-bonus turns so the round plan stays pinned.
        self.update_recapture_lines(enemyAttackPath, perfTimer)

        if self.all_in_plan is not None:
            self.viable_win_conditions.add(WinCondition.KillAllIn)
        if self.projected_loss_all_in_active:
            self.viable_win_conditions.add(WinCondition.KillAllIn)

        with perfTimer.begin_move_event('WCA rough offense'):
            self._get_rough_offense(perfTimer)

        with perfTimer.begin_move_event('WCA US -> ENEMY city contest check'):
            ableToContestEnemyCity = self.is_able_to_contest_enemy_city(perfTimer, validGeneralPositions=validGeneralPositions)

        if ableToContestEnemyCity:
            self.viable_win_conditions.add(WinCondition.ContestEnemyCity)
            self.is_contesting_cities = True
            if self.opponent_tracker.get_current_team_scores_by_player(self.target_player).cityCount == 2:
                self.viable_win_conditions.add(WinCondition.KillAllIn)

        with perfTimer.begin_move_event('WCA economy recover check'):
            ableToWinOrRecoverEconomically = self.is_able_to_win_or_recover_economically()

        if ableToWinOrRecoverEconomically:
            self.viable_win_conditions.add(WinCondition.WinOnEconomy)
        else:
            self.viable_win_conditions.add(WinCondition.KillAllIn)

        with perfTimer.begin_move_event('WCA defend econ lead check'):
            defendingEconomicLeadWorks = self.is_winning_and_defending_economic_lead_wont_lose_economy()

        if defendingEconomicLeadWorks:
            self.viable_win_conditions.add(WinCondition.DefendEconomicLead)

        with perfTimer.begin_move_event('WCA city contest loss threat'):
            threatOfLossToCityContest = self.is_threat_of_loss_to_city_contest(perfTimer)

        if threatOfLossToCityContest:
            if WinCondition.WinOnEconomy in self.viable_win_conditions:
                self.viable_win_conditions.add(WinCondition.DefendContestedFriendlyCity)

    def is_able_to_contest_enemy_city(
            self,
            perfTimer: PerformanceTimer,
            validGeneralPositions: typing.Sequence[Tile] | None = None) -> bool:
        didEnemyTakeHardToDefendEarlyCity = False
        cycleTurn = self.map.cycleTurn
        remainingTurns = self.map.remainingCycleTurns
        if cycleTurn == 0:
            self.is_contesting_cities = False

        enTargetCities = self.city_analyzer.get_sorted_enemy_scores()

        # frCapThreat = self.get_rough_estimate_friendly_attack(turns=15)
        # enDefPoss = self.get_rough_estimate_enemy_defense(turns=15)

        frArmyStats = self.opponent_tracker.get_current_cycle_stats_by_player(self.map.player_index)
        enArmyStats = self.opponent_tracker.get_current_cycle_stats_by_player(self.target_player)
        if enArmyStats is None:
            self.is_contesting_cities = False
            return False

        frScores = self.opponent_tracker.get_current_team_scores_by_player(self.map.player_index)
        enScores = self.opponent_tracker.get_current_team_scores_by_player(self.target_player)
        if enScores.cityCount == len(enArmyStats.players):
            self.is_contesting_cities = False
            return False

        currentlyOwnedContestedEnCities = [c for c in self.city_analyzer.owned_contested_cities if not self.territories.is_tile_in_friendly_territory(c)]
        for city in self.map.players[self.map.player_index].cities:
            if city not in currentlyOwnedContestedEnCities and self.board_analysis.intergeneral_analysis.bMap[city] * 2 < self.board_analysis.intergeneral_analysis.aMap[city]:
                currentlyOwnedContestedEnCities.append(city)

        baseFrCities = frScores.cityCount - len(currentlyOwnedContestedEnCities)
        baseEnCities = enScores.cityCount + len(currentlyOwnedContestedEnCities)

        ableToContest = False

        rawADists = self.board_analysis.intergeneral_analysis.aMap.raw
        rawBDists = self.board_analysis.intergeneral_analysis.bMap.raw
        
        # Calculate army strength - if enemy has very little army, distance matters less (they can't reinforce effectively)
        frStandingArmy = frScores.standingArmy
        enStandingArmy = enScores.standingArmy
        frTotalArmy = frStandingArmy + frArmyStats.approximate_fog_army_available_total
        enTotalArmy = enStandingArmy + enArmyStats.approximate_fog_army_available_total
        
        # Cities are contestable if the enemy is not significantly closer (enemy distance > 0.5 * our distance)
        # This allows contesting far cities where we're not strictly closer but still reasonably close
        # ADDITION: If enemy has very little army (< 15), we can contest even if they're closer (within reason)
        enemyHasVeryLittleArmy = enTotalArmy < 15
        
        if self._verbose_logging_enabled:
            self.info(f'WCA_CONTEST_ARMY frArmy={frTotalArmy} enArmy={enTotalArmy} enemyHasVeryLittleArmy={enemyHasVeryLittleArmy}')
            for c, score in enTargetCities[:5]:
                if self.map.is_tile_on_team_with(c, self.target_player):
                    enDist = rawBDists[c.tile_index]
                    frDist = rawADists[c.tile_index]
                    passesDistance = enDist > 0.5 * frDist
                    # If enemy has very little army, allow if we're not extremely far (our distance < 5x their distance)
                    passesArmy = enemyHasVeryLittleArmy and frDist < 5.0 * enDist
                    self.info(f'WCA_CONTEST_FILTER city={c} enDist={enDist} ourDist={frDist} passesDistance={passesDistance} passesArmy={passesArmy}')
        
        def is_city_contestable(city: Tile) -> bool:
            if not self.map.is_tile_on_team_with(city, self.target_player):
                return False
            enDist = rawBDists[city.tile_index]
            frDist = rawADists[city.tile_index]
            passesDistance = enDist > 0.5 * frDist
            passesArmy = enemyHasVeryLittleArmy and frDist < 5.0 * enDist
            return passesDistance or passesArmy
        
        contestableCities = [c for c, score in enTargetCities if is_city_contestable(c)][0:2]

        baselineWinRequirement = 0.5   # 0.5 equates to 12.5 tile econ advantage by holding the city
        if self.is_contesting_cities:
            baselineWinRequirement = 0.2
        cityCapsRequiredToReachWinningStatus = baselineWinRequirement + enScores.tileCount / 25 - frScores.tileCount / 25 + baseEnCities - baseFrCities

        cityCaps = len(currentlyOwnedContestedEnCities)

        if cityCaps >= cityCapsRequiredToReachWinningStatus:
            ableToContest = True

        self.contestable_cities.update(currentlyOwnedContestedEnCities)

        if self._verbose_logging_enabled: logbook.info(f'baseFrCities {baseFrCities}, baseEnCities {baseEnCities}, cityCapsRequiredToReachWinningStatus {cityCapsRequiredToReachWinningStatus:.2f}. Cities already contested: {len(currentlyOwnedContestedEnCities)}  {str(currentlyOwnedContestedEnCities)}')

        self.contestable_city_offense_plans = {}

        ourOffense = 0
        if self.our_best_attack_plan is not None:
            ourOffense = self.our_best_attack_plan.gathered_army
        baseAttackTime = max(min(self.board_analysis.inter_general_distance, remainingTurns), self.recommended_offense_plan_turns)
        if self._verbose_logging_enabled: logbook.info(
            f'WCA_CONTEST_ATTACK_TIME turn={self.map.turn} cycleTurn={cycleTurn} remainingTurns={remainingTurns} '
            f'interGeneralDistance={self.board_analysis.inter_general_distance} '
            f'recommendedOffensePlanTurns={self.recommended_offense_plan_turns} '
            f'ourBestAttackPlanArmy={ourOffense} baseAttackTime={baseAttackTime}'
        )

        # self.contestable_city_defense_plans = {}
        if len(contestableCities) > 0:
            with perfTimer.begin_move_event(f'WCA contest enemy city loop contestableCities={len(contestableCities)}'):
                # then we can plan around one of their cities
                for city in contestableCities:
                    ourDistanceToCity = self.board_analysis.intergeneral_analysis.aMap.raw[city.tile_index]
                    attackTime = max(8, min(baseAttackTime, ourDistanceToCity + 8))
                    enemyDistanceToCity = self.board_analysis.intergeneral_analysis.bMap.raw[city.tile_index]
                    # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
                    # Speculative fog-predicted cities may only be contested
                    # through a safe approach; unsafe approach neighbors are
                    # excluded from the approximate attack plan, and a
                    # predicted city with no safe approach at all is rejected.
                    predictedReserve = get_predicted_city_army_reserve(city)
                    unsafeApproachNegs: typing.Set[Tile] = set()
                    if predictedReserve > 0:
                        safeApproaches = get_safe_predicted_city_approaches(self.map, city)
                        if len(safeApproaches) == 0:
                            logbook.info(
                                f'WCA_PREDICTED_CITY_REJECT city={city} reason=no_safe_approaches '
                                f'reserve={predictedReserve} turn={self.map.turn}')
                            continue
                        unsafeApproachNegs = {
                            t for t in city.movable
                            if not t.isObstacle and not t.isNotPathable
                        } - safeApproaches
                    ourOffensePlan = self.get_approximate_attack_plan_against(
                        [city], inTurns=attackTime, asPlayer=self.map.player_index,
                        preferValuePerTurn=True, negativeTiles=unsafeApproachNegs)
                    ogAttackTime = attackTime
                    attackTime = ourOffensePlan.length
                    ourOffensePlan.econValue = 0.0
                    for t in ourOffensePlan.tiles:
                        if self.opponent_tracker._team_lookup_by_player[t.player] == enArmyStats.team:
                            ourOffensePlan.econValue += ITERATIVE_EXPANSION_EN_CAP_VAL
                        elif t.player == -1:
                            ourOffensePlan.econValue += 1.0
                    ourOffense = ourOffensePlan.gathered_army
                    isFogPrediction = False
                    # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
                    # Keep the old *0.9 fog penalty for ANY undiscovered isTempFogPrediction
                    # tile (predicted generals included); speculative cities additionally
                    # subtract the full 15-army reserve where the old code only took 6.
                    if not city.discovered and city.isTempFogPrediction:
                        ourOffense = int(ourOffense * 0.9)
                        ourOffense -= max(6, predictedReserve)
                        isFogPrediction = True
                    ourOffensePlan.econValue += self.opponent_tracker.estimate_city_contest_econ_value(self.map.player_index, self.target_player, ourOffense)
                    self.contestable_city_offense_plans[city] = ourOffensePlan
                    if self._verbose_logging_enabled: logbook.info(
                        f'\r\nWCA_EN_CITY_OFFENSE_PLAN city={city} ogAttackTime={ogAttackTime} attackTime={attackTime} '
                        f'ourDistanceToCity={ourDistanceToCity} enemyDistanceToCity={enemyDistanceToCity} '
                        f'offensePlanLength={ourOffensePlan.length} offenseGatherTurns={ourOffensePlan.gather_turns} '
                        f'offenseGatheredArmy={ourOffense} isFogPrediction={str(isFogPrediction)[0]}'
                    )
                    defenseMethod = 'none'

                    numRecentContests = self.get_city_contest_counts_by_player_team_in_last_turns(city=city, player=self.target_player, last_turns=100)
                    rawDistFactor = 0.45
                    contestNearbyExhaustionFactor = 0.25
                    enDefense = 0
                    rawDistPart = round(rawDistFactor * enemyDistanceToCity)
                    contestHistPart = round(contestNearbyExhaustionFactor * enemyDistanceToCity * numRecentContests)
                    contestTimesDistance = rawDistPart + contestHistPart
                    fogDefenseTurns = attackTime - contestTimesDistance
                    context = f'(attackTime({attackTime}) - contestTimesDistance({contestTimesDistance}=({rawDistFactor} * enemyDistanceToCity({enemyDistanceToCity}))={rawDistPart} + {contestHistPart}=({contestNearbyExhaustionFactor} * enemyDistanceToCity({enemyDistanceToCity}) * numRecentContests({numRecentContests}))))'
                    if fogDefenseTurns > 0:
                        enDefense = self.opponent_tracker.get_approximate_fog_army_risk(
                            self.target_player,
                            cityLimit=None,
                            inTurns=fogDefenseTurns,
                            logContext=f'WCA_EN_CITY_DEFENSE_FOG city={city} turns={fogDefenseTurns} {context}',
                        )
                        defenseMethod = f'raw_fog_{fogDefenseTurns}_turns'
                    if self._verbose_logging_enabled: logbook.info(
                        f'WCA_EN_CITY_DEFENSE_FOG city={city} targetPlayer={self.target_player} '
                        f'fogDefenseTurns={fogDefenseTurns}={context}\r\n '
                        f'cityLimit=None fogDefense={enDefense} ourOffense={ourOffense} '
                        f'ourDistanceToCity={ourDistanceToCity} '
                        f'interGeneralDistance={self.board_analysis.inter_general_distance}\r\n'
                    )
                    # TODO why we using this instead of just the get attack plan against... which should do the same thing?
                    bestVisibleDefenseTurns, bestVisibleDefenseValue = self.get_dynamic_turns_visible_defense_against([city], fogDefenseTurns, asPlayer=self.target_player, minArmy=ourOffense)
                    if self._verbose_logging_enabled: logbook.info(
                        f'WCA_EN_CITY_DEFENSE_VISIBLE city={city} targetPlayer={self.target_player} '
                        f'visibleDefenseTurns={bestVisibleDefenseTurns} visibleDefenseValue={bestVisibleDefenseValue} '
                        f'visibleDefenseInputTurns={fogDefenseTurns} minArmy={ourOffense} initialFogDefense={enDefense}'
                    )
                    if bestVisibleDefenseTurns > 0:
                        visibleVt = bestVisibleDefenseValue / bestVisibleDefenseTurns
                        fogVt = enDefense / attackTime
                        if self._verbose_logging_enabled: logbook.info(
                            f'WCA_EN_CITY_DEFENSE_COMPARE city={city} visibleVt={visibleVt:.2f} '
                            f'fogVt={fogVt:.2f} visibleDefenseValue={bestVisibleDefenseValue} '
                            f'visibleDefenseTurns={bestVisibleDefenseTurns} initialFogDefense={enDefense} attackTime={attackTime}'
                        )

                        if visibleVt > fogVt:
                            remainingFogDefenseTurns = attackTime - bestVisibleDefenseTurns
                            remainingFogDefense = self.opponent_tracker.get_approximate_fog_army_risk(
                                self.target_player,
                                cityLimit=None,
                                inTurns=remainingFogDefenseTurns,
                                logContext=f'WCA_EN_CITY_REMAINING_FOG_DEFENSE city={city}',
                            )
                            if self._verbose_logging_enabled: logbook.info(
                                f'WCA_EN_CITY_DEFENSE_SELECTED city={city} method=visible_plus_remaining_fog '
                                f'visibleDefenseValue={bestVisibleDefenseValue} visibleDefenseTurns={bestVisibleDefenseTurns} '
                                f'visibleVt={visibleVt:.2f} initialFogDefense={enDefense} fogVt={fogVt:.2f} '
                                f'remainingFogDefense={remainingFogDefense} remainingFogDefenseTurns={remainingFogDefenseTurns} '
                                f'remainingFogCityLimit=2 finalDefense={bestVisibleDefenseValue + remainingFogDefense}'
                            )
                            enDefense = bestVisibleDefenseValue + remainingFogDefense
                            defenseMethod = f'visible_{bestVisibleDefenseValue}_plus_remaining_fog_{remainingFogDefense}'
                        elif self._verbose_logging_enabled:
                            logbook.info(
                                f'WCA_EN_CITY_DEFENSE_SELECTED city={city} method=initial_fog '
                                f'initialFogDefense={enDefense} fogDefenseTurns={fogDefenseTurns} '
                                f'visibleDefenseValue={bestVisibleDefenseValue} visibleDefenseTurns={bestVisibleDefenseTurns}'
                            )
                    elif self._verbose_logging_enabled:
                        logbook.info(
                            f'WCA_EN_CITY_DEFENSE_SELECTED city={city} method=initial_fog_no_visible_defense '
                            f'initialFogDefense={enDefense} fogDefenseTurns={fogDefenseTurns}'
                        )

                    if ourOffense > enDefense:
                        self.info(f'+ Cont {str(city)} enDef {enDefense} {fogDefenseTurns}t < atk {ourOffense} {attackTime}t - def {defenseMethod}')
                        # TODO expected control turns?
                        self.contestable_cities.add(city)
                        cityCaps += 1
                        if cityCaps >= cityCapsRequiredToReachWinningStatus:
                            ableToContest = True
                    else:
                        self.info(f'- Cont {str(city)} enDef {enDefense} {fogDefenseTurns}t > atk {ourOffense} {attackTime}t - def {defenseMethod}')
                        self.contestable_city_offense_plans.pop(city, None)
            #
            # if len(contestableCities) > 3:
            #     remainingCities = contestableCities[3:]
            #     ourOffense = self.get_approximate_attack_against(remainingCities, inTurns=attackTime, asPlayer=self.map.player_index)
            #
            #     if ourOffense > enDefense:
            #         logbook.info(f'able to contest some cities with expected enDefense {enDefense} vs our offense {ourOffense}')
            #         self.target_cities.update(remainingCities)
            #         cityCaps += 1
            #         if cityCaps >= cityCapsRequiredToReachWinningStatus:
            #             ableToContest = True
            #     else:
            #         logbook.info(f'NOT able to contest some cities with expected enDefense {enDefense} vs our offense {ourOffense}')
        elif self.target_player_location is not None:
            # we dont know where their cities are, but we can try to search if the attack is strong enough.
            # ourOffense = self.get_approximate_attack_against(self.target_player_location, inTurns=attackTime, asPlayer=self.map.player_index)
            defenseExtraTurns = 0
            if not self.target_player_location.isGeneral:
                targetPlayerObj = self.map.players[self.target_player]
                tilesWeHaveSeen = set([t for t in targetPlayerObj.tiles if t.discovered])
                tileCountUnseen = targetPlayerObj.tileCount - len(tilesWeHaveSeen)

                cutoffIncrease = 1 + int(tileCountUnseen / 2)
                defenseExtraTurns = cutoffIncrease

                # UnitTests/test_WinConditionDefenseFogCap.py::WinConditionDefenseFogCapTests.test_valid_general_positions_limit_target_defense_turns -
                # a narrow valid-general candidate set bounds how long the enemy can spend reinforcing an unseen general;
                # two adjacent candidates mean at most one extra turn of uncertainty, not half the unseen land count.
                if validGeneralPositions is not None and 0 < len(validGeneralPositions) <= 20:
                    defenseExtraTurns = min(cutoffIncrease, max(0, len(validGeneralPositions) - 1))

            fogDefenseTurns = baseAttackTime + defenseExtraTurns
            enDefense = self.opponent_tracker.get_approximate_fog_army_risk(
                self.target_player,
                cityLimit=4,
                inTurns=fogDefenseTurns,
                logContext=f'WCA_TARGET_LOCATION_DEFENSE_FOG target={self.target_player_location}',
            )
            if self._verbose_logging_enabled: logbook.info(
                f'WCA_TARGET_LOCATION_DEFENSE_FOG target={self.target_player_location} targetPlayer={self.target_player} '
                f'baseAttackTime={baseAttackTime} defenseExtraTurns={defenseExtraTurns} fogDefenseTurns={fogDefenseTurns} '
                f'cityLimit=4 fogDefense={enDefense} ourOffense={ourOffense}'
            )

            bestVisibleDefenseTurns, bestVisibleDefenseValue = self.get_dynamic_turns_visible_defense_against([self.target_player_location], baseAttackTime, asPlayer=self.target_player)
            if self._verbose_logging_enabled: logbook.info(
                f'WCA_TARGET_LOCATION_DEFENSE_VISIBLE target={self.target_player_location} targetPlayer={self.target_player} '
                f'visibleDefenseTurns={bestVisibleDefenseTurns} visibleDefenseValue={bestVisibleDefenseValue} '
                f'visibleDefenseInputTurns={baseAttackTime} initialFogDefense={enDefense}'
            )
            if bestVisibleDefenseTurns > 0:
                visibleVt = bestVisibleDefenseValue / bestVisibleDefenseTurns
                fogVt = enDefense / baseAttackTime
                if self._verbose_logging_enabled: logbook.info(
                    f'WCA_TARGET_LOCATION_DEFENSE_COMPARE target={self.target_player_location} visibleVt={visibleVt:.2f} '
                    f'fogVt={fogVt:.2f} visibleDefenseValue={bestVisibleDefenseValue} '
                    f'visibleDefenseTurns={bestVisibleDefenseTurns} initialFogDefense={enDefense} baseAttackTime={baseAttackTime}'
                )

                if visibleVt > fogVt:
                    remainingFogDefenseTurns = baseAttackTime - bestVisibleDefenseTurns
                    remainingFogDefense = self.opponent_tracker.get_approximate_fog_army_risk(
                        self.target_player,
                        cityLimit=2,
                        inTurns=remainingFogDefenseTurns,
                        logContext=f'WCA_TARGET_LOCATION_REMAINING_FOG_DEFENSE target={self.target_player_location}',
                    )
                    if self._verbose_logging_enabled: logbook.info(
                        f'WCA_TARGET_LOCATION_DEFENSE_SELECTED target={self.target_player_location} method=visible_plus_remaining_fog '
                        f'visibleDefenseValue={bestVisibleDefenseValue} visibleDefenseTurns={bestVisibleDefenseTurns} '
                        f'visibleVt={visibleVt:.2f} initialFogDefense={enDefense} fogVt={fogVt:.2f} '
                        f'remainingFogDefense={remainingFogDefense} remainingFogDefenseTurns={remainingFogDefenseTurns} '
                        f'remainingFogCityLimit=2 finalDefense={bestVisibleDefenseValue + remainingFogDefense}'
                    )
                    enDefense = bestVisibleDefenseValue + remainingFogDefense
                elif self._verbose_logging_enabled:
                    logbook.info(
                        f'WCA_TARGET_LOCATION_DEFENSE_SELECTED target={self.target_player_location} method=initial_fog '
                        f'initialFogDefense={enDefense} fogDefenseTurns={fogDefenseTurns} '
                        f'visibleDefenseValue={bestVisibleDefenseValue} visibleDefenseTurns={bestVisibleDefenseTurns}'
                    )
            elif self._verbose_logging_enabled:
                logbook.info(
                    f'WCA_TARGET_LOCATION_DEFENSE_SELECTED target={self.target_player_location} method=initial_fog_no_visible_defense '
                    f'initialFogDefense={enDefense} fogDefenseTurns={fogDefenseTurns}'
                )

            if ourOffense > enDefense:
                if self._verbose_logging_enabled: logbook.info(f'able to contest {str(self.target_player_location)} with expected enDefense {enDefense} vs our offense {ourOffense}')
                self.contestable_cities.add(self.target_player_location)
                cityCaps += 1
                if cityCaps >= cityCapsRequiredToReachWinningStatus:
                    ableToContest = True
            else:
                if self._verbose_logging_enabled: logbook.info(f'NOT able to contest {str(self.target_player_location)} with expected enDefense {enDefense} vs our offense {ourOffense}')

        self.is_contesting_cities = ableToContest
        bestAttackCity = min(
            [
                city for city in self.contestable_cities
                if city.isCity
                and rawBDists[city.tile_index] < rawADists[city.tile_index]
                and rawADists[city.tile_index] < self.board_analysis.inter_general_distance
            ],
            key=lambda city: rawADists[city.tile_index],
            default=None,
        )
        if bestAttackCity is not None:
            self.best_target_player_attack_target = bestAttackCity
        else:
            self.best_target_player_attack_target = self.target_player_location
        logbook.info(f'city contest analysis: {len(self.contestable_cities)} contestable, ableToContest={ableToContest}, baseAttackTime={baseAttackTime}')
        return ableToContest

    def is_able_to_win_or_recover_economically(self) -> bool:
        enStatsMinus1 = self.opponent_tracker.get_last_cycle_stats_by_player(self.target_player, cyclesToGoBack=0)
        frStatsMinus1 = self.opponent_tracker.get_last_cycle_stats_by_player(self.map.player_index, cyclesToGoBack=0)

        enScoreMinus1 = self.opponent_tracker.get_last_cycle_score_by_player(self.target_player, cyclesToGoBack=0)
        frScoreMinus1 = self.opponent_tracker.get_last_cycle_score_by_player(self.map.player_index, cyclesToGoBack=0)

        enStatsMinus2 = self.opponent_tracker.get_last_cycle_stats_by_player(self.target_player, cyclesToGoBack=1)
        frStatsMinus2 = self.opponent_tracker.get_last_cycle_stats_by_player(self.map.player_index, cyclesToGoBack=1)

        enScoreMinus2 = self.opponent_tracker.get_last_cycle_score_by_player(self.target_player, cyclesToGoBack=1)
        frScoreMinus2 = self.opponent_tracker.get_last_cycle_score_by_player(self.map.player_index, cyclesToGoBack=1)

        if frScoreMinus2 is None or frScoreMinus1 is None or frStatsMinus2 is None or frStatsMinus1 is None:
            return True

        losingByTwoCyclesAgo = self.get_economic_diff_against_target_player(cyclesAgo=2)

        losingByOneCyclesAgo = self.get_economic_diff_against_target_player(cyclesAgo=1)

        # losingByNow = self.get_economic_diff_against_target_player(cyclesAgo=0)

        if self._verbose_logging_enabled: logbook.info(f'losingByTwoCyclesAgo {losingByTwoCyclesAgo}, losingByOneCyclesAgo {losingByOneCyclesAgo}')

        if -1 > losingByTwoCyclesAgo > losingByOneCyclesAgo + 1:
            logbook.info(f'We appear to be losing more and more on economy.')
            return False

        return True

    def get_city_contest_counts_by_player_team_in_last_turns(self, city: Tile, player: int, last_turns: int = 100) -> int:
        """

        :param city:
        :param player:
        :param last_turns:
        :return: The number of times the city was contested in the last N turns by player
        """
        cityHist = self.city_contestation_history.get(city, None)
        if cityHist is None:
            return 0

        totalContests = 0
        teams = self.map.team_ids_by_player_index
        frTeam = teams[player]
        stopTurn = self.map.turn - last_turns
        for cityOwnershipTransfer in reversed(cityHist):
            if cityOwnershipTransfer.turn < stopTurn:
                break
            if teams[cityOwnershipTransfer.player] == frTeam:
                totalContests += 1
        return totalContests

    def get_city_contest_army_amounts_by_player_team_in_last_turns(self, city: Tile, player: int, last_turns: int = 100) -> int:
        """

        :param city:
        :param player:
        :param last_turns:
        :return: The amount of army the city was contested with in the last N turns by player
        """
        cityHist = self.city_contestation_history.get(city, None)
        if cityHist is None:
            return 0

        totalArmy = 0
        teams = self.map.team_ids_by_player_index
        frTeam = teams[player]
        stopTurn = self.map.turn - last_turns
        for cityOwnershipTransfer in reversed(cityHist):
            if cityOwnershipTransfer.turn < stopTurn:
                break
            if teams[cityOwnershipTransfer.player] == frTeam:
                totalArmy += cityOwnershipTransfer.army
        return totalArmy

    def is_winning_and_defending_economic_lead_wont_lose_economy(self) -> bool:
        return self.opponent_tracker.winning_on_economy(byRatio=1.04, offset=-10)

    def force_kill_all_in_if_projected_round_loss(
            self,
            bot,
            expansion_plan: ExpansionPotential,
            enemy_expansion_plan: ExpansionPotential,
            economyRatioRequired: float = 0.90,
            armyRatioRequired: float = 0.90,
            minimumEconomyGap: float = 10.0
    ) -> bool:
        if self.target_player == -1:
            return False

        ourStats = self.opponent_tracker.get_current_team_scores_by_player(self.map.player_index)
        enemyStats = self.opponent_tracker.get_current_team_scores_by_player(self.target_player)
        # Tests/test_CityRoundDecisions.py::test_should_not_invent_enemy_cities_or_force_all_in_while_chipping_neutral_city
        # Physical round projection (end-of-round tiles/cities/army and next-cycle
        # income) replaces the old weighted cumulative_econ_value arithmetic: buying
        # a city must not read as losing the ROUND when the recurring income it
        # buys keeps next-cycle income competitive.
        outcome = project_round_outcome(
            self.map, ourStats, enemyStats, expansion_plan, enemy_expansion_plan, bot.timings.cycleTurns)

        ourProjectedEconomy = outcome.friendly.next_cycle_income
        enemyProjectedEconomy = outcome.enemy.next_cycle_income
        ourProjectedArmy = outcome.friendly.army
        enemyProjectedArmy = outcome.enemy.army
        projectedEconomyGap = enemyProjectedEconomy - ourProjectedEconomy
        economyLost = ourProjectedEconomy < enemyProjectedEconomy * economyRatioRequired and projectedEconomyGap >= minimumEconomyGap
        armyLost = ourProjectedArmy < enemyProjectedArmy * armyRatioRequired

        logbook.info(
            f'WCA_PROJECTED_ROUND_LOSS turn={self.map.turn} '
            f'ourProjectedEconomy={ourProjectedEconomy:.2f} enemyProjectedEconomy={enemyProjectedEconomy:.2f} '
            f'ourProjectedEndTiles={outcome.friendly.tile_count} enemyProjectedEndTiles={outcome.enemy.tile_count} '
            f'ourProjectedCities={outcome.friendly.city_count} enemyProjectedCities={outcome.enemy.city_count} '
            f'projectedEconomyGap={projectedEconomyGap:.2f} '
            f'economyRatioRequired={economyRatioRequired:.2f} '
            f'ourProjectedArmy={ourProjectedArmy} enemyProjectedArmy={enemyProjectedArmy} '
            f'armyRatioRequired={armyRatioRequired:.2f} economyLost={economyLost} armyLost={armyLost}'
        )

        if not economyLost or not armyLost:
            return False

        self.all_in_plan = BM.BotKillTiming.BotKillTiming.find_all_in_option(bot)
        if self.all_in_plan is None:
            self.info(
                f'WCA projected round loss found no viable KillAllIn plan: '
                f'econ {ourProjectedEconomy:.2f} vs {enemyProjectedEconomy:.2f}, '
                f'army {ourProjectedArmy:.2f} vs {enemyProjectedArmy:.2f}'
            )
            return False

        self.viable_win_conditions = {WinCondition.KillAllIn}
        self.projected_loss_all_in_active = True
        self.projected_loss_all_in_target = self.all_in_plan.tail.tile
        bot.is_all_in_losing = True
        bot.all_in_losing_counter = max(bot.all_in_losing_counter, 1)
        self.info(
            f'WCA KillAllIn: will lose '
            f'econ {ourProjectedEconomy:.0f} vs {enemyProjectedEconomy:.0f}, '
            f'army {ourProjectedArmy} vs {enemyProjectedArmy}, '
            f'allInPlan {self.all_in_plan}'
        )
        return True

    def is_threat_of_loss_to_city_contest(self, perfTimer: PerformanceTimer) -> bool:
        weAreSlightlyAhead = self.opponent_tracker.winning_on_economy(byRatio=1.1, offset=-10)
        if WinCondition.DefendContestedFriendlyCity in self.last_viable_win_conditions:
            weAreSlightlyAhead = self.opponent_tracker.winning_on_economy(byRatio=1.03, offset=-4)

        oldDefTurns = self.recommended_city_defense_plan_turns
        self.recommended_city_defense_plan_turns = 0

        mostForwardCity = None
        # we don't consider cities less than 4 closer to the enemy to require defense.
        mostForwardDist = self.board_analysis.inter_general_distance - 4

        with perfTimer.begin_move_event(f'WCA city contest score loop playerCityScores={len(self.city_analyzer.player_city_scores)}'):
            for city, score in self.city_analyzer.player_city_scores.items():
                cityDist = self.get_tile_dist_to_enemy(city)
                if cityDist < mostForwardDist:
                    mostForwardCity = city
                    mostForwardDist = cityDist

        self.most_forward_defense_city = mostForwardCity

        if not weAreSlightlyAhead:
            return False

        with perfTimer.begin_move_event(f'WCA city contest sum defend city armies defendCities={len(self.defend_cities)}'):
            sumArmyOnDefCities = 0
            for city in self.defend_cities:
                sumArmyOnDefCities += city.army

        with perfTimer.begin_move_event('WCA city contest fog risk'):
            fogRisk = self.opponent_tracker.get_approximate_fog_army_risk(self.target_player, cityLimit=5, inTurns=10)
        if fogRisk < sumArmyOnDefCities:
            return False

        maxThreat = 0
        maxThreatTurns = 9
        analyzedCount = 0
        playerCities = self.map.players[self.map.player_index].cities
        with perfTimer.begin_move_event(f'WCA ENEMY -> US city contest threat loop playerCities={len(playerCities)} maxAnalyzed=4'):
            for city in sorted(playerCities, key=lambda t: self.board_analysis.intergeneral_analysis.bMap.raw[t.tile_index]):
                isEnemySide = self.board_analysis.intergeneral_analysis.bMap.raw[city.tile_index] * 1.2 < self.board_analysis.intergeneral_analysis.aMap.raw[city.tile_index]
                isContested = self.was_city_recently_contested(city)

                if not isEnemySide and not isContested:
                    continue
                if not isContested:
                    continue
                analyzedCount += 1

                if analyzedCount > 4:
                    break

                threatAllowedTurns = oldDefTurns - 1
                if threatAllowedTurns < 5:
                    threatAllowedTurns = 20

                approxThreatTurns, approxThreat = self.get_dynamic_turns_approximate_attack_against(city, maxTurns=threatAllowedTurns, asPlayer=self.target_player)

                approxDefTurns, approxDef = self.get_dynamic_turns_visible_defense_against(tiles=[city], maxTurns=threatAllowedTurns, asPlayer=self.map.player_index, minArmy=approxThreat)

                if approxThreat > approxDef + city.army:
                    self.defend_cities.add(city)
                    if approxThreat - city.army > maxThreat:
                        maxThreat = approxThreat - city.army
                        maxThreatTurns = approxThreatTurns

        numRiskyCities = len(self.defend_cities)
        sortOfWinningEconCurrently = self.opponent_tracker.winning_on_economy(byRatio=0.9)

        wouldStillBeWinningIfLostRiskies = self.opponent_tracker.winning_on_economy(byRatio=1.0, offset=-50 * numRiskyCities)

        self.recommended_city_defense_plan_turns = maxThreatTurns

        couldLose = numRiskyCities > 0 and sortOfWinningEconCurrently and not wouldStillBeWinningIfLostRiskies

        return couldLose

    def get_approximate_attack_against(
            self,
            tiles: typing.List[Tile],
            inTurns: int,
            asPlayer: int,
            timeLimit: float = 0.005,
            forceFogRisk: bool = False,
            negativeTiles: typing.Set[Tile] | None = None,
            noLog: bool = False
    ) -> int:
        """
        Does NOT include the army ON the target tile.

        @param tiles:
        @param inTurns:
        @param asPlayer:
        @param timeLimit:
        @param forceFogRisk: If true, force a return of the fog risk
        @param negativeTiles:
        @param noLog:
        @return:
        """
        plan = self.get_approximate_attack_plan_against(
            tiles=tiles,
            inTurns=inTurns,
            asPlayer=asPlayer,
            timeLimit=timeLimit,
            forceFogRisk=forceFogRisk,
            negativeTiles=negativeTiles,
            noLog=noLog,
        )

        return plan.gathered_army

    def get_approximate_attack_plan_against(
            self,
            tiles: typing.List[Tile],
            inTurns: int,
            asPlayer: int,
            timeLimit: float = 0.005,
            forceFogRisk: bool = False,
            negativeTiles: typing.Set[Tile] | None = None,
            noLog: bool = False,
            fogPenaltyTurns: int = 0,
            preferValuePerTurn: bool = False,
    ) -> GatherCapturePlan:
        """
        Does NOT include the army ON the target tile.

        @param tiles:
        @param inTurns:
        @param asPlayer:
        @param timeLimit:
        @param forceFogRisk: If true, force a return of the fog risk
        @param negativeTiles:
        @param noLog:
        @param fogPenaltyTurns: The number of penalty turns to apply against usage of fog risk army (eg if enemy army just came from this area so you know their fog army is probably far away)
        @return:
        """
        if DebugHelper.IS_DEBUGGING:
            timeLimit *= 4
            timeLimit += 0.01

        if negativeTiles is None:
            negativeTiles = set(tiles)
        else:
            negativeTiles = set(negativeTiles)
            negativeTiles.update(tiles)
        if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(
                f'APPROX_ATTACK_INPUT asPlayer={asPlayer} inTurns={inTurns} forceFogRisk={forceFogRisk} '
                f'targets={WinConditionAnalyzer._format_attack_debug_tiles(tiles)} '
                f'negativeCount={len(negativeTiles)} negativeTiles={WinConditionAnalyzer._format_attack_debug_tiles(negativeTiles)}'
            )

        bestPlan = []
        bestValue = 0
        bestFogRisk = 0
        bestTurns = 1

        value, usedTurns, gatherNodes = Gather.knapsack_max_gather_with_values(
            self.map,
            tiles,
            inTurns - 1,
            negativeTiles=negativeTiles,
            searchingPlayer=asPlayer,
            # skipFunc=lambda t, o: not t.visible,
            # viewInfo=self.viewInfo if self.info_render_gather_values else None,
            # skipTiles=skipTiles,
            distPriorityMap=self.board_analysis.intergeneral_analysis.bMap,
            # priorityTiles=priorityTiles,
            includeGatherTreeNodesThatGatherNegative=True,
            incrementBackward=False,
            useTrueValueGathered=False,
            cutoffTime=time.perf_counter() + timeLimit,
            shouldLog=False,
            fastMode=True,
            # priorityMatrix=priorityMatrix
        )

        use_fog = not self.map.is_player_friendly(asPlayer) and not self.map.has_crystal_clear
        if use_fog:
            value = max(0, value - self._get_excess_fog_army_gathered(gatherNodes, asPlayer))

        prunedGatherTurns, prunedValue, prunedGatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
            GatherTreeNode.clone_nodes(gatherNodes),
            minArmy=1,
            searchingPlayer=asPlayer,
            teams=MapBase.get_teams_array(self.map),
            additionalIncrement=0,
            noLog=noLog,
            # preferPrune=self.expansion_plan.preferred_tiles if self.expansion_plan is not None else None
            )

        # if preferValuePerTurn and prunedValue / prunedGatherTurns > value / usedTurns:
        #     if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
        #         logbook.info(f'>> PRUNE + VALUE_PER_TURN gather attack {prunedValue / prunedGatherTurns} > {value / usedTurns}')
        #     value = prunedValue
        #     usedTurns = prunedGatherTurns
        #     gatherNodes = prunedGatherNodes

        fogVal = self.get_additional_fog_gather_risk_for_gather_nodes(gatherNodes, asPlayer, inTurns, forceFogRisk=forceFogRisk, fogPenaltyTurns=fogPenaltyTurns)
        fogRiskValue = value + fogVal
        if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(
                f'\r\nAPPROX_ATTACK_RAW_RESULT value={value} usedTurns={usedTurns} fogVal={fogVal} '
                f'gatherNodeCount={len(gatherNodes)}'
            )

        if fogRiskValue > bestValue:
            if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'>> RAW gather attack {fogRiskValue} in {inTurns}, > best {bestValue} in {bestTurns}t')
            bestValue = fogRiskValue
            bestPlan = gatherNodes
            bestFogRisk = fogVal
            bestTurns = max(1, inTurns)
        elif not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'<  RAW gather attack {fogRiskValue} in {inTurns}t, < best {bestValue} in {bestTurns}t')

        if use_fog:
            prunedValue = max(0, prunedValue - self._get_excess_fog_army_gathered(prunedGatherNodes, asPlayer))
        prunedFogVal = self.get_additional_fog_gather_risk_for_gather_nodes(prunedGatherNodes, asPlayer, inTurns, forceFogRisk=forceFogRisk, fogPenaltyTurns=fogPenaltyTurns)
        prunedFogRiskValue = prunedValue + prunedFogVal
        if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(
                f'APPROX_ATTACK_PRUNED_RESULT prunedValue={prunedValue} prunedTurns={prunedGatherTurns} prunedFogVal={prunedFogVal} '
                f'prunedNodeCount={len(prunedGatherNodes)}, prunedFogRiskValue={prunedFogRiskValue}'
            )
        if prunedFogRiskValue > bestValue:
            if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'>> PRUNE + FOG gather attack {prunedFogRiskValue} in {inTurns}, > best {bestValue} in {bestTurns}t')
            bestValue = prunedFogRiskValue
            bestPlan = prunedGatherNodes
            bestFogRisk = prunedFogVal
            bestTurns = max(1, inTurns)
        elif not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'<  PRUNE + FOG gather attack {prunedFogRiskValue} in {inTurns}t, < best {bestValue} in {bestTurns}t')

        if preferValuePerTurn:
            prunedShortTurns = prunedGatherTurns  # TODO + 1
            prunedFogShortVal = self.get_additional_fog_gather_risk_for_gather_nodes(prunedGatherNodes, asPlayer, prunedShortTurns, forceFogRisk=forceFogRisk, fogPenaltyTurns=fogPenaltyTurns)
            prunedFogShortRiskValue = prunedValue + prunedFogShortVal
            if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(
                    f'APPROX_ATTACK_PRUNED_SHORT_RESULT prunedValue={prunedValue} prunedTurns={prunedGatherTurns} prunedFogShortVal={prunedFogShortVal} '
                    f'prunedNodeCount={len(prunedGatherNodes)}, prunedFogShortRiskValue={prunedFogShortRiskValue}'
                )
            if prunedShortTurns > 0 and prunedFogShortRiskValue / prunedShortTurns > bestValue / bestTurns:
                if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'>> PRUNE + FOG SHORT gather attack {prunedFogShortRiskValue} in {prunedShortTurns}, > best {bestValue} in {bestTurns}t')
                bestValue = prunedFogShortRiskValue
                bestPlan = prunedGatherNodes
                bestFogRisk = prunedFogShortVal
                bestTurns = max(1, prunedShortTurns)
            elif not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'<  PRUNE + FOG SHORT gather attack {prunedFogShortRiskValue} in {prunedShortTurns}t, < best {bestValue} in {bestTurns}t')

        attackPathRiskVal: int = 0
        if use_fog:
            maxAttack = self.get_best_attack_path_from_fog_by_army_per_turn(tiles, asPlayer, inTurns, negativeTiles=negativeTiles)  # TODO inTurns - fogPenaltyTurns ?
        else:
            maxAttack = self.get_best_attack_path_from_anywhere_by_army_per_turn(tiles, asPlayer, inTurns, negativeTiles=negativeTiles)
        if maxAttack is not None and maxAttack.length > 0:
            attackPathRiskVal = int(maxAttack.value)
            fakeGathNodes = [maxAttack.convert_to_tree_nodes(self.map, asPlayer)]
            if use_fog:
                attackPathRiskVal = max(0, attackPathRiskVal - self._get_excess_fog_army_gathered(fakeGathNodes, asPlayer))

            if (not preferValuePerTurn and attackPathRiskVal > bestValue) or (preferValuePerTurn and attackPathRiskVal / maxAttack.length > bestValue / bestTurns):
                if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'>> MAX PATH {attackPathRiskVal} in {maxAttack.length}, > best {bestValue} in {bestTurns}t')
                bestValue = attackPathRiskVal
                bestPlan = fakeGathNodes
                bestFogRisk = 0
                bestTurns = max(1, maxAttack.length)

            if use_fog:
                addlRisk = self.get_additional_fog_gather_risk_for_gather_nodes(fakeGathNodes, asPlayer, inTurns, forceFogRisk=forceFogRisk, fogPenaltyTurns=fogPenaltyTurns)
                attackPathRiskVal += addlRisk
                if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(
                        f'APPROX_MAX_ATTACK_PATH_RESULT pathValue={maxAttack.value} addlRisk={addlRisk} '
                        f'pathLen={maxAttack.length} path={maxAttack}'
                    )

                if (not preferValuePerTurn and attackPathRiskVal > bestValue) or (preferValuePerTurn and attackPathRiskVal / inTurns > bestValue / bestTurns):
                    if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                        logbook.info(f'>> MAX PATH + FOG {attackPathRiskVal} in {inTurns}, > best {bestValue} in {bestTurns}t')
                    bestValue = attackPathRiskVal
                    bestPlan = fakeGathNodes
                    bestFogRisk = addlRisk
                    bestTurns = max(1, inTurns)
                elif not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'<  MAX PATH + FOG {attackPathRiskVal} in {inTurns}t, < best {bestValue} in {bestTurns}t')
        elif use_fog:
            if forceFogRisk:
                attackPathRiskVal = self.opponent_tracker.get_approximate_fog_army_risk(asPlayer, inTurns=inTurns - fogPenaltyTurns)
                if (not preferValuePerTurn and attackPathRiskVal > bestValue) or (preferValuePerTurn and attackPathRiskVal / inTurns > bestValue / bestTurns):
                    if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                        logbook.info(f'>> NO PATH + FOG {attackPathRiskVal} in {inTurns}, > best {bestValue} in {bestTurns}t')
                    bestValue = attackPathRiskVal
                    bestPlan = []
                    bestFogRisk = attackPathRiskVal
                    bestTurns = max(1, inTurns)
                elif not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'<  NO PATH + FOG {attackPathRiskVal} in {inTurns}t, < best {bestValue} in {bestTurns}t but no gatherTreeNodes')
            elif not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(f'<  NO MAX PATH FOUND')

        if not noLog and DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'concluded get_approximate_attack_against, value {fogRiskValue} or {prunedFogRiskValue} or {attackPathRiskVal}')

        plan = GatherCapturePlan.build_from_root_nodes(
            self.map,
            bestPlan,
            negativeTiles=negativeTiles,
            searchingPlayer=asPlayer,
            onlyCalculateFriendlyArmy=False,
            priorityMatrix=None,
            includeGatherPriorityAsEconValues=False,
            includeCapturePriorityAsEconValues=False,
            cloneNodes=False,
        )
        fogTurns = bestTurns - plan.length
        if fogTurns > 0:
            plan.include_additional_fog_gather(fogTurns, bestFogRisk)

        plan.gathered_army = bestValue

        return plan

    def get_dynamic_turns_visible_defense_against(
            self,
            tiles: typing.List[Tile],
            maxTurns: int,
            asPlayer: int,
            timeLimit: float = 0.07,
            minArmy: int = 1,
            negativeTiles: typing.Set[Tile] | None = None
    ) -> typing.Tuple[int, int]:
        """
        Max-value-per-turn known tile gather + fog option, or full gather minus fog option.
        Use for players you have full vision of, or when you do not want to include the players fogRisk army.

        returns turns, gatheredVal
        """
        plan = self.get_dynamic_turns_visible_defense_plan_against(
            tiles=tiles,
            maxTurns=maxTurns,
            asPlayer=asPlayer,
            timeLimit=timeLimit,
            minArmy=minArmy,
            negativeTiles=negativeTiles,
        )
        return plan.length, plan.gathered_army

    # UnitTests/test_WinConditionDefenseFogCap.py::WinConditionDefenseFogCapTests.test_dynamic_attack_caps_phantom_fog_army_to_opponent_prediction -
    # concrete fog tiles are beliefs, not extra economy: once their gathered movable army exceeds OpponentTracker's
    # current mobile-plus-city fog pool, the excess is phantom army and must not increase enemy attack/defense estimates.
    def _get_excess_fog_army_gathered(self, gatherNodes: typing.List[GatherTreeNode], asPlayer: int) -> int:
        """Return gathered hidden-team army above OpponentTracker's current predicted fog army ceiling."""
        if self.map.is_player_on_team_with(asPlayer, self.map.player_index):
            return 0

        gatheredFogArmy = sum(
            max(0, node.tile.army - 1)
            for node in GatherTreeNode.iterate_tree_nodes(gatherNodes)
            if not node.tile.visible and self.map.is_player_on_team_with(node.tile.player, asPlayer))
        stats = self.opponent_tracker.get_current_cycle_stats_by_player(asPlayer)
        if stats is None:
            return 0

        predictedFogMax = max(0, stats.approximate_fog_army_available_total + stats.approximate_fog_city_army)
        return max(0, gatheredFogArmy - predictedFogMax)

    def get_dynamic_turns_visible_defense_plan_against(
            self,
            tiles: typing.List[Tile],
            maxTurns: int,
            asPlayer: int,
            timeLimit: float = 0.05,
            minArmy: int = 1,
            negativeTiles: typing.Set[Tile] | None = None
    ) -> GatherCapturePlan:
        """
        Max-value-per-turn known tile gather + fog option, or full gather minus fog option.
        Use for players you have full vision of, or when you do not want to include the players fogRisk army.

        returns turns, gatheredVal, gatheredNodes
        """
        if DebugHelper.IS_DEBUGGING:
            timeLimit *= 4

        # UnitTests/test_WinConditionDefenseFogCap.py::WinConditionDefenseFogCapTests.test_visible_defense_excludes_invisible_enemy_fog_tiles -
        # player.tiles can omit invisible enemy-owned grid cells, so visible-defense negatives must come from the whole map;
        # otherwise phantom fog tiles leak into a plan that is explicitly supposed to count visible defense only.
        negs = {t for t in self.map.get_all_tiles() if t.player == asPlayer and not t.visible}
        if negativeTiles is not None:
            negs.update(negativeTiles)

        value, usedTurns, gatherNodes = Gather.knapsack_max_gather_with_values(
            self.map,
            tiles,
            maxTurns,
            negativeTiles=negs,
            searchingPlayer=asPlayer,
            # skipFunc=skipFunc,
            # viewInfo=self.viewInfo if self.info_render_gather_values else None,
            # skipTiles=skipTiles,
            distPriorityMap=self.board_analysis.intergeneral_analysis.bMap,
            # priorityTiles=priorityTiles,
            includeGatherTreeNodesThatGatherNegative=False,
            incrementBackward=False,
            useTrueValueGathered=True,
            cutoffTime=time.perf_counter() + timeLimit,
            shouldLog=False,
            fastMode=True
            # priorityMatrix=priorityMatrix
        )

        if self._verbose_logging_enabled: logbook.info(f'concluded get_dynamic_visible_defense_against gather as p{asPlayer}, value {value}, usedTurns {usedTurns}')

        if value > 0:
            prunedTurns, prunedValue, prunedNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                gatherNodes,
                minArmy=minArmy,
                searchingPlayer=asPlayer,
                teams=MapBase.get_teams_array(self.map),
                # viewInfo=self.viewInfo if self.info_render_gather_values else None,
                allowBranchPrune=False
            )

            for tile in tiles:
                if self.map.is_tile_on_team_with(tile, asPlayer):
                    value += tile.army - 1

            if self._verbose_logging_enabled: logbook.info(f'concluded get_dynamic_visible_defense_against prune as p{asPlayer}, prunedValue {prunedValue}, prunedTurns {prunedTurns}')

            plan = GatherCapturePlan.build_from_root_nodes(
                self.map,
                prunedNodes,
                negativeTiles=negs,
                searchingPlayer=asPlayer,
                onlyCalculateFriendlyArmy=False,
                priorityMatrix=None,
                includeGatherPriorityAsEconValues=False,
                includeCapturePriorityAsEconValues=False,
                cloneNodes=False,
            )

            return plan

        logbook.info(f'concluded get_dynamic_visible_defense_against zeros')
        return GatherCapturePlan(
            [],
            self.map,
            econValue=0.0,
            turnsTotalInclCap=0,
            gatherValue=0,
            gatherCapturePoints=0.0,
            gatherTurns=0,
            requiredDelay=0,
            friendlyCityCount=0,
            enemyCityCount=0,
        )

    def get_dynamic_turns_approximate_attack_against(
            self,
            tile: Tile,
            maxTurns: int,
            asPlayer: int,
            timeLimit: float = 0.005
    ) -> typing.Tuple[int, int]:
        """
        Max-value-per-turn known tile gather + fog option, or full gather minus fog option.
        Use for fog players attacking things, as well as attacking as visible / friendly players.

        returns turns, attackValue
        @param tile:
        @param maxTurns:
        @param asPlayer:
        @param timeLimit:
        @return:
        """

        plan = self.get_dynamic_turns_approximate_attack_plan_against(
            tile=tile,
            maxTurns=maxTurns,
            asPlayer=asPlayer,
            timeLimit=timeLimit,
        )

        return plan.length, plan.gathered_army

    def get_dynamic_turns_approximate_attack_plan_against(
            self,
            tile: Tile,
            maxTurns: int,
            asPlayer: int,
            timeLimit: float = 0.01,
            negativeTiles: TileSet | None = None,
            minTurns: int = 0
    ) -> GatherCapturePlan:
        """
        returns gather capture plan.
        Max-value-per-turn known tile gather + fog option.
        Use for fog players attacking things, as well as attacking as visible / friendly players.

        @param tile:
        @param maxTurns:
        @param asPlayer:
        @param timeLimit:
        @param minTurns:
        @param negativeTiles:

        @return: turns, attackValue, nodes
        """
        curTiles = [tile]
        if DebugHelper.IS_DEBUGGING:
            timeLimit *= 4

        value, usedTurns, gatherNodes = Gather.knapsack_max_gather_with_values(
            self.map,
            curTiles,
            maxTurns,
            negativeTiles=negativeTiles,
            searchingPlayer=asPlayer,
            # skipFunc=skipFunc,
            # viewInfo=self.viewInfo if self.info_render_gather_values else None,
            # skipTiles=skipTiles,
            distPriorityMap=self.board_analysis.intergeneral_analysis.bMap,
            # priorityTiles=priorityTiles,
            includeGatherTreeNodesThatGatherNegative=False,
            incrementBackward=False,
            useTrueValueGathered=True,
            cutoffTime=time.perf_counter() + timeLimit,
            shouldLog=False,
            fastMode=True
            # priorityMatrix=priorityMatrix
        )

        playerHasFog = not self.map.is_player_on_team_with(self.map.player_index, asPlayer)
        attackVal = value
        if playerHasFog:
            attackVal = max(0, attackVal - self._get_excess_fog_army_gathered(gatherNodes, asPlayer))

        if self._verbose_logging_enabled: logbook.info(f'get_dynamic_attack_against {tile} gather for total {attackVal}, raw gather {value}')

        finalTurns: int = 0
        finalAttack: int = 0
        finalFogRisk: int = 0
        finalNodes = []

        if attackVal > 0:
            prunedTurns, prunedValue, prunedNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                [g.deep_clone() for g in gatherNodes],
                minArmy=1,
                searchingPlayer=asPlayer,
                teams=MapBase.get_teams_array(self.map),
                minTurns=minTurns,
                noLog=True,
                allowNegative=False,
                # viewInfo=self.viewInfo if self.info_render_gather_values else None,
                allowBranchPrune=False
            )

            if playerHasFog:
                prunedValue = max(0, prunedValue - self._get_excess_fog_army_gathered(prunedNodes, asPlayer))
            pruneFogRisk = 0
            if playerHasFog:
                pruneFogRisk = self.get_additional_fog_gather_risk_for_gather_nodes(prunedNodes, asPlayer, prunedTurns)
            attackPruned = prunedValue + pruneFogRisk
            if self._verbose_logging_enabled: logbook.info(f'concluded get_dynamic_attack_against prune {tile} gather turns {prunedTurns} for total {attackPruned}, pruned gather {prunedValue}, pruneFogRisk {pruneFogRisk}')

            if prunedTurns > 0 and attackPruned / prunedTurns > attackVal / maxTurns:
                finalTurns, finalAttack, finalNodes = prunedTurns, max(0, attackPruned), prunedNodes
                finalFogRisk = pruneFogRisk
            else:
                if self._verbose_logging_enabled:
                    logbook.error(f'Prune wasnt the max value per turn...?')
                finalTurns, finalAttack, finalNodes = maxTurns, max(0, attackVal), gatherNodes
        else:
            if self._verbose_logging_enabled: logbook.info(f'concluded get_dynamic_attack_against, zeros')

        plan = GatherCapturePlan.build_from_root_nodes(
            self.map,
            finalNodes,
            negativeTiles=negativeTiles,
            searchingPlayer=asPlayer,
            onlyCalculateFriendlyArmy=False,
            priorityMatrix=None,
            includeGatherPriorityAsEconValues=False,
            includeCapturePriorityAsEconValues=False,
            cloneNodes=False,
        )

        if playerHasFog:
            plan.gathered_army = max(0, plan.gathered_army - self._get_excess_fog_army_gathered(finalNodes, asPlayer))

        fogTurns = finalTurns - plan.length
        if fogTurns > 0:
            plan.include_additional_fog_gather(fogTurns, finalFogRisk)

        return plan

    def get_dynamic_approximate_attack_defense(
            self,
            tile: Tile,
            negativeTiles: TileSet,
            minTurns: int = 0,
            maxTurns: int = 35,
            attackingPlayer: int = -1,
            defendingPlayer: int = -1,
            noLog: bool = False,
            defensePenaltyTurns: int = 0,
    ) -> typing.Tuple[int, int, int]:
        """
        returns foundTurns, approxAttack, approxDef

        @param tile: The tile to attack
        @param negativeTiles: negative tiles in the attack (but not the defense)
        @param minTurns: The minimum number of turns allowed
        @param maxTurns: The maximum number of turns allowed.
        @param attackingPlayer:
        @param defendingPlayer:
        @param noLog: if False, do not log.
        @param defensePenaltyTurns: The number of turns to apply a defense penalty to the defense estimate (if we know for example they just wasted a bunch of moves re-contesting this city and their large armies are likely at least N tiles away etc)
        @return:
        """

        attackPlan, defPlan = self.get_dynamic_approximate_attack_defense_plans(
            tile=tile,
            negativeTiles=negativeTiles,
            minTurns=minTurns,
            maxTurns=maxTurns,
            attackingPlayer=attackingPlayer,
            defendingPlayer=defendingPlayer,
            noLog=noLog,
            defensePenaltyTurns=defensePenaltyTurns,
        )

        return attackPlan.length, attackPlan.gathered_army, defPlan.gathered_army

    def get_dynamic_approximate_attack_defense_plans(
            self,
            tile: Tile,
            negativeTiles: TileSet,
            minTurns: int = 0,
            maxTurns: int = 35,
            attackingPlayer: int = -1,
            defendingPlayer: int = -1,
            noLog: bool = False,
            defensePenaltyTurns: int = 0,
    ) -> typing.Tuple[GatherCapturePlan, GatherCapturePlan]:
        """
        returns attackPlan, defensePlan

        @param tile: The tile to attack
        @param negativeTiles: negative tiles in the attack (but not the defense)
        @param minTurns: The minimum number of turns allowed
        @param maxTurns: The maximum number of turns allowed.
        @param attackingPlayer:
        @param defendingPlayer:
        @param noLog: if False, do not log.
        @param defensePenaltyTurns: The number of turns to apply a defense penalty to the defense estimate (if we know for example they just wasted a bunch of moves re-contesting this city and their large armies are likely at least N tiles away etc)
        @return:
        """

        if attackingPlayer == -1:
            attackingPlayer = self.map.player_index
        if defendingPlayer == -1:
            defendingPlayer = tile.player

        attackPlan = self.get_dynamic_turns_approximate_attack_plan_against(
            tile,
            maxTurns,
            attackingPlayer,
            0.005,
            negativeTiles=negativeTiles,
            minTurns=minTurns,
        )

        defensePlan = self.get_approximate_attack_plan_against(
            [tile],
            attackPlan.length,
            defendingPlayer,
            0.005,
            forceFogRisk=False,
            negativeTiles=None,
            noLog=True,
            fogPenaltyTurns=defensePenaltyTurns,
        )

        curDiff = attackPlan.gathered_army - defensePlan.gathered_army
        if not noLog:
            logbook.info(f'atk/def @{tile}: diff {curDiff} in {attackPlan.length}t (attack {attackPlan.gathered_army}, def {defensePlan.gathered_army}, penaltyT {defensePenaltyTurns})')

        return attackPlan, defensePlan

    def is_city_forward_relative_to_central_point(self, city: Tile, offset: int = 3):
        if self.board_analysis.central_defense_point is None:
            return True

        if self.get_tile_dist_to_enemy(city) + offset < self.get_tile_dist_to_enemy(self.board_analysis.central_defense_point):
            return True

        return False

    def get_tile_dist_to_enemy(self, tile: Tile) -> int:
        return self.board_analysis.intergeneral_analysis.bMap.raw[tile.tile_index]

    def get_additional_fog_gather_risk_for_gather_nodes(
            self,
            gatherNodes: typing.List[GatherTreeNode],
            asPlayer: int,
            inTurns: int,
            forceFogRisk: bool = False,
            fogPenaltyTurns: int = 0) -> int:
        """

        @param gatherNodes:
        @param asPlayer:
        @param inTurns:
        @param forceFogRisk:
        @param fogPenaltyTurns: Number of turns to apply fog penalty of. If it would cause the turns to go negative, cityCount is penalized.
        @return:
        """
        if self.map.is_player_on_team_with(asPlayer, self.map.player_index):
            return 0

        numFogTiles = SearchUtils.Counter(0)

        gatheredFogTilesArmy = SearchUtils.Counter(0)

        for node in GatherTreeNode.iterate_tree_nodes(gatherNodes):
            if node.tile.visible:
                continue

            numFogTiles.value += 1
            if self.map.is_player_on_team_with(node.tile.player, asPlayer):
                gatheredFogTilesArmy.value += node.tile.army - 1
            # else:
            #     fogValue.value -= node.tile.army + 1

        turnsUsed = 0
        for t in gatherNodes:
            turnsUsed += t.gatherTurns

        # if their gather doesn't hit the fog, or they didn't gather at all, we can't include fog in this plan. :)
        if turnsUsed == 0 or numFogTiles.value == 0:
            if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                logbook.info(
                    f'FOG_GATHER_RISK_EARLY_RETURN asPlayer={asPlayer} inTurns={inTurns} forceFogRisk={forceFogRisk} '
                    f'turnsUsed={turnsUsed} numFogTiles={numFogTiles.value} gatheredFogTilesArmy={gatheredFogTilesArmy.value} '
                    f'gatherNodeCount={len(gatherNodes)}'
                )
            return 0

        turnsLeft = inTurns - turnsUsed

        excessGatheredFogArmy = self._get_excess_fog_army_gathered(gatherNodes, asPlayer)
        cappedGatheredFogTilesArmy = max(0, gatheredFogTilesArmy.value - excessGatheredFogArmy)
        expectedArmyFromFog = self.opponent_tracker.get_approximate_fog_army_risk(asPlayer, inTurns=turnsLeft - fogPenaltyTurns) - cappedGatheredFogTilesArmy
        distPenalty = max(0, 8 - turnsLeft)
        if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'get_additional_fog_gather_risk gatheredFogTilesArmy {gatheredFogTilesArmy.value}, cappedGatheredFogTilesArmy {cappedGatheredFogTilesArmy}, numFogTiles {numFogTiles.value}, inTurns {turnsLeft} (inTurns {inTurns} - turnsUsed {turnsUsed}), expectedArmyFromFog {expectedArmyFromFog}')
        if numFogTiles.value > inTurns // 7 + 1:  # Where the fuck did this  // 7 come from? And the 8, and the 10 for distPenalty? This whole function is a complete shitshow
            return max(0, expectedArmyFromFog - distPenalty)

        if forceFogRisk:
            if numFogTiles.value > 0:
                return max(0, expectedArmyFromFog - distPenalty)

            # TODO this is very wrong; rough approximation of the cost to go through our territory. In reality we should use the worst case flank path, instead.
            return max(0, expectedArmyFromFog - 10 - distPenalty)

        return 0

    def get_economic_diff_against_target_player(self, cyclesAgo: int = 0) -> int:
        """
        Negative means we are losing. Positive means we are winning.

        By emptyVal, returns the economic diff RIGHT NOW. If cyclesAgo > 0, checks that many cycles ago (where 1 means the start of this cycle).

        @param cyclesAgo:
        @return:
        """

        enStats = self.opponent_tracker.get_current_cycle_stats_by_player(self.target_player)
        frStats = self.opponent_tracker.get_current_cycle_stats_by_player(self.map.player_index)

        enScore = self.opponent_tracker.get_current_team_scores_by_player(self.target_player)
        frScore = self.opponent_tracker.get_current_team_scores_by_player(self.map.player_index)

        if cyclesAgo > 0:
            enStats = self.opponent_tracker.get_last_cycle_stats_by_player(self.target_player, cyclesToGoBack=cyclesAgo - 1)
            frStats = self.opponent_tracker.get_last_cycle_stats_by_player(self.map.player_index, cyclesToGoBack=cyclesAgo - 1)

            enScore = self.opponent_tracker.get_last_cycle_score_by_player(self.target_player, cyclesToGoBack=cyclesAgo - 1)
            frScore = self.opponent_tracker.get_last_cycle_score_by_player(self.map.player_index, cyclesToGoBack=cyclesAgo - 1)

        if frStats is None or enStats is None:
            return 0

        frEcon = frScore.tileCount + (frScore.cityCount - frStats.cities_gained) * 25
        enEcon = enScore.tileCount + (enScore.cityCount - enStats.cities_gained) * 25

        return frEcon - enEcon

    def get_best_attack_path_from_fog_by_army_per_turn(self, tiles: typing.List[Tile], asPlayer: int, inTurns: int, negativeTiles: typing.Set[Tile] | None) -> Path | None:
        """

        :param tiles:
        :param asPlayer:
        :param inTurns:
        :param negativeTiles:
        :return:
        """
        if negativeTiles is None:
            negativeTiles = set()
        else:
            negativeTiles = negativeTiles.copy()
        negativeTiles.update(tiles)

        def valueFunc(tile: Tile, prioVals) -> typing.Tuple | None:
            if not tile in self.board_analysis.flankable_fog_area_matrix:
                return None
            if tile.visible:
                return None
            if tile.player != asPlayer:
                return None

            depth, negArmySum = prioVals
            if depth == 0:
                return None
            if negArmySum > 0:
                return 0 - negArmySum
            else:
                return (0 - negArmySum) / depth

        def prioFunc(nextTile: Tile, prioVals) -> typing.Tuple | None:
            depth, negArmySum = prioVals

            if (negativeTiles is None or nextTile not in negativeTiles) and nextTile.visible:
                if self.map.is_player_on_team_with(nextTile.player, asPlayer):
                    negArmySum -= nextTile.army
                else:
                    negArmySum += nextTile.army
            # always leaving 1 army behind. + because this is negative.
            negArmySum += 1

            return depth + 1, negArmySum

        startTiles = {}
        for tile in tiles:
            startTiles[tile] = ((0, 0), 0)

        if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'Looking for {inTurns}t max path to fog from {str(tiles)}')
        path = SearchUtils.breadth_first_dynamic_max(
            self.map,
            startTiles,
            # goalFunc=lambda tile, armyAmt, dist: armyAmt + tile.army > 0 and tile in self.player_targets,  # + tile.army so that we find paths that reach tiles regardless of killing them.
            valueFunc=valueFunc,
            priorityFunc=prioFunc,
            negativeTiles=negativeTiles,
            # skipTiles=skip,
            maxTime=0.1,
            maxDepth=inTurns ,
            noNeutralCities=True,
            searchingPlayer=asPlayer,
            noLog=True)

        if path is not None:
            return path.get_reversed()
        return None

    def get_best_attack_path_from_anywhere_by_army_per_turn(self, tiles: typing.List[Tile], asPlayer: int, inTurns: int, negativeTiles: typing.Set[Tile] | None) -> Path | None:
        """

        :param tiles:
        :param asPlayer:
        :param inTurns:
        :param negativeTiles:
        :return:
        """
        if negativeTiles is None:
            negativeTiles = set()
        else:
            negativeTiles = negativeTiles.copy()
        negativeTiles.update(tiles)

        def valueFunc(tile: Tile, prioVals) -> typing.Tuple | None:
            if tile.player != asPlayer:
                return None

            depth, negArmySum = prioVals
            if depth == 0:
                return None
            if negArmySum > 0:
                return 0 - negArmySum
            else:
                return (0 - negArmySum) / depth

        def prioFunc(nextTile: Tile, prioVals) -> typing.Tuple | None:
            depth, negArmySum = prioVals

            if (negativeTiles is None or nextTile not in negativeTiles) and nextTile.visible:
                if self.map.is_player_on_team_with(nextTile.player, asPlayer):
                    negArmySum -= nextTile.army
                else:
                    negArmySum += nextTile.army
            # always leaving 1 army behind. + because this is negative.
            negArmySum += 1

            return depth + 1, negArmySum

        startTiles = {}
        for tile in tiles:
            startTiles[tile] = ((0, 0), 0)

        if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
            logbook.info(f'Looking for {inTurns}t max path from {str(tiles)}')
        path = SearchUtils.breadth_first_dynamic_max(
            self.map,
            startTiles,
            # goalFunc=lambda tile, armyAmt, dist: armyAmt + tile.army > 0 and tile in self.player_targets,  # + tile.army so that we find paths that reach tiles regardless of killing them.
            valueFunc=valueFunc,
            priorityFunc=prioFunc,
            negativeTiles=negativeTiles,
            # skipTiles=skip,
            maxTime=0.1,
            maxDepth=inTurns ,
            noNeutralCities=True,
            searchingPlayer=asPlayer,
            noLog=True)

        if path is not None:
            return path.get_reversed()
        return None

    def calculate_basic_defense_against_general(
            self,
            defensive_spanning_tree: typing.Set[Tile],
            general: Tile,
            sketchiest_flank_path: Path | None,
            timeLimit: float = 0.05
    ):
        """
        Calculates basic defense against general threat.

        Determines how much army we can gather on the defensive spanning tree in
        (number of moves from our general to the closest flank fog point) moves.

        @param defensive_spanning_tree: The main defensive spanning tree tiles
        @param general: Our general tile
        @param sketchiest_flank_path: The sketchiest potential inbound flank path (for fog point distance)
        @param timeLimit: Time limit for the gather calculation
        """
        # Reset stats
        self.basic_defense_general_moves = 0
        self.basic_defense_general_turns = 0
        self.basic_defense_general_army = 0
        self.basic_defense_general_tiles = set()

        if not defensive_spanning_tree:
            return

        # Calculate defense horizon: distance from general to closest flank fog point
        if sketchiest_flank_path is not None:
            # Use the tail of the flank path as the closest fog point
            closest_flank_tile = sketchiest_flank_path.tail.tile
            self.basic_defense_general_moves = self.board_analysis.intergeneral_analysis.aMap.raw[closest_flank_tile.tile_index]
        else:
            # Default to inter-general distance / 3 if no flank path
            self.basic_defense_general_moves = max(5, self.board_analysis.inter_general_distance // 3)

        # Cap at reasonable max to avoid excessive gather time
        max_defense_moves = min(self.basic_defense_general_moves, 25)

        if max_defense_moves <= 0:
            return

        # Calculate gather on defensive spanning tree to the general
        # Use the spanning tree tiles as target sources
        spanning_tree_list = list(defensive_spanning_tree)
        if not spanning_tree_list:
            return

        # Get defense plan against general
        defense_plan = self.get_dynamic_turns_visible_defense_plan_against(
            tiles=[general],
            maxTurns=max_defense_moves,
            asPlayer=self.map.player_index,
            timeLimit=timeLimit,
            negativeTiles=None
        )

        self.basic_defense_general_turns = defense_plan.length
        self.basic_defense_general_army = defense_plan.gathered_army
        self.basic_defense_general_tiles = defense_plan.tileSet

    def calculate_basic_defense_against_forward_spanning_tree(
            self,
            defensive_spanning_tree: typing.Set[Tile],
            forward_point: Tile | None,
            timeLimit: float = 0.05
    ):
        """
        Calculates basic defense on the forward defensive spanning tree.

        @param defensive_spanning_tree: The main defensive spanning tree tiles
        @param forward_point: A point on the forward defensive spanning tree (e.g., most forward defense city or central defense point)
        @param timeLimit: Time limit for the gather calculation
        """
        # Reset stats
        self.basic_defense_forward_moves = 0
        self.basic_defense_forward_turns = 0
        self.basic_defense_forward_army = 0
        self.basic_defense_forward_tiles = set()

        if not defensive_spanning_tree or forward_point is None:
            return

        # Use distance from forward point to general as the moves horizon
        self.basic_defense_forward_moves = self.board_analysis.intergeneral_analysis.aMap.raw[forward_point.tile_index]

        # Cap at reasonable max
        max_defense_moves = min(self.basic_defense_forward_moves, 25)

        if max_defense_moves <= 0:
            return

        # Calculate gather on defensive spanning tree to the forward point
        defense_plan = self.get_dynamic_turns_visible_defense_plan_against(
            tiles=[forward_point],
            maxTurns=max_defense_moves,
            asPlayer=self.map.player_index,
            timeLimit=timeLimit,
            negativeTiles=None
        )

        self.basic_defense_forward_turns = defense_plan.length
        self.basic_defense_forward_army = defense_plan.gathered_army
        self.basic_defense_forward_tiles = defense_plan.tileSet

    def _get_rough_offense(self, perfTimer: PerformanceTimer) -> None:
        """Prepare the current turn's rough attack plan for city and all-in evaluation."""
        attackTime = max(10, min(self.map.remainingCycleTurns, self.board_analysis.inter_general_distance + 5))
        self.our_best_attack_plan = None
        self.our_best_attack_plan_turn = self.map.turn
        if self._verbose_logging_enabled: logbook.info(
            f'WCA_ROUGH_OFFENSE_START target={self.target_player_location} remainingCycleTurns={self.map.remainingCycleTurns} '
            f'interGeneralDistance={self.board_analysis.inter_general_distance} initialAttackTime={attackTime}'
        )

        if self.target_player_location is not None and not self.target_player_location.isObstacle:
            with perfTimer.begin_move_event('WCA rough offense attack plan'):
                self.our_best_attack_plan = self.get_dynamic_turns_approximate_attack_plan_against(self.target_player_location, maxTurns=attackTime, asPlayer=self.map.player_index)
            if self.our_best_attack_plan:
                if self._verbose_logging_enabled: logbook.info(
                    f'WCA_ROUGH_OFFENSE_PLAN target={self.target_player_location} planLength={self.our_best_attack_plan.length} '
                    f'gatherTurns={self.our_best_attack_plan.gather_turns} gatheredArmy={self.our_best_attack_plan.gathered_army} '
                    f'oldAttackTime={attackTime} newRecommendedOffensePlanTurns={self.our_best_attack_plan.gather_turns}'
                )
                attackTime = self.our_best_attack_plan.gather_turns

        self.recommended_offense_plan_turns = attackTime
        if self._verbose_logging_enabled: logbook.info(
            f'WCA_ROUGH_OFFENSE_DONE recommendedOffensePlanTurns={self.recommended_offense_plan_turns} '
            f'hasPlan={self.our_best_attack_plan is not None}'
        )
