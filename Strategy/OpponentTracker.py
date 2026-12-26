from __future__ import annotations

import json
import math
import logbook
import typing

import Path
import SearchUtils
from ArmyTracker import Army
from MapMatrix import MapMatrix
from StrategyModels import CycleStatsData, PlayerMoveCategory, UnresolvedEmergenceData
from StrategyModels.CaptureArmyAccounting import (
    CaptureArmyLossEstimate,
    CaptureFogPoolTransfer,
    CaptureFogSnapshot,
    CapturePlayerScoreSnapshot,
    estimate_capture_army_loss,
    get_capture_fog_pool_transfer,
    get_capture_score_uncertainty)
from ViewInfo import ViewInfo, TargetStyle
from base.client.map import MapBase, TeamStats, Tile, Player, PLAYER_CHAR_BY_INDEX, GeneralTrade

ENABLE_DEBUG_ASSERTS = False
SAFE_PLAYERS_CAP = 20
"""Must always be at least one more than the max game size"""
UNRESOLVED_EMERGENCE_HISTORY_ROUNDS_TO_SERIALIZE = 10
FOG_GATHER_RETRACE_CYCLE_LENGTH = 4
FOG_GATHER_HIGH_VALUE_MOVES_PER_RETRACE_CYCLE = 3
FOG_CITY_RETRACE_CYCLE_LENGTH = 3
FOG_CITY_HIGH_VALUE_MOVES_PER_RETRACE_CYCLE = 2
FOG_CITY_COUNT_FOR_FULL_MANAGEMENT_SLIPPAGE = 5
FOG_CITY_SMALL_EMERGENCE_PULL_THRESHOLD = 2


class FogGatherQueue(object):
    def __init__(self, player: int):
        self.player: int = player

        self.length: int = 0
        """The number of fog tiles the player has in queue. Includes 1s."""

        self.gatherable_length: int = 0
        """The number of gatherable fog tiles the player has in queue. So excludes 1's and 0's."""

        self.total_sum: int = 0
        """The sum of all ungathered fog army tile amounts"""

        # self._gather_amts: typing.Dict[int, int] = {}
        self._gather_amts: typing.List[int] = []
        self._gather_amt_max: int = 0

    @property
    def cur_max_tile_size(self) -> int:
        return self._gather_amt_max

    def get_amount_dict(self) -> typing.Dict[int, int]:
        return {size: amount for size, amount in enumerate(self._gather_amts) if amount > 0}

    def get_amount_list(self) -> typing.Tuple[int, typing.List[int]]:
        """Returns maxSize, sizeIndexingToCountList"""
        return self._gather_amt_max, self._gather_amts.copy()

    def set_amount_for_size(self, tileSize: int, numTiles: int):
        existingAmt = self.get_or_create_count(tileSize)
        if existingAmt == numTiles:
            return

        self.total_sum -= tileSize * existingAmt
        self.total_sum += tileSize * numTiles
        self.length -= existingAmt
        if tileSize > 1:
            self.gatherable_length -= existingAmt

        self._gather_amts[tileSize] = numTiles

        if numTiles > 0:
            if tileSize > self._gather_amt_max:
                self._gather_amt_max = tileSize
        else:
            if self._gather_amt_max == tileSize:
                self._gather_amt_max = self.find_next_max_amount_under(tileSize)

        self.length += numTiles
        if tileSize > 1:
            self.gatherable_length += numTiles

    def append(self, tileSize: int):
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_assume_absurd_fog_city:
        # vision-lost tiles can arrive with army <= _gather_amt_max (e.g. a 0-army fog
        # tile on an empty queue), which skipped get_or_create_count and left
        # _gather_amts too short to index. Always size the list for the index.
        self.get_or_create_count(tileSize)
        if tileSize > self._gather_amt_max:
            self._gather_amt_max = tileSize

        self._gather_amts[tileSize] += 1
        self.total_sum += tileSize
        self.length += 1
        if tileSize > 1:
            self.gatherable_length += 1

    def increment_army_bonus(self):
        if self.length == 0:
            return

        self._gather_amt_max += 1
        # tests (test_should_not_assume_absurd_fog_city): a queue containing only
        # bucket-0 entries (e.g. a 0-army vision-lost tile) has len(_gather_amts)==1,
        # so index 1 is out of range; get_count is bounds-checked and returns 0.
        self.gatherable_length += self.get_count(1)

        self.get_or_create_count(self._gather_amt_max)
        # does not produce i = 0
        for i in range(self._gather_amt_max, 0, -1):
            self._gather_amts[i] = max(0, self._gather_amts[i - 1])

        self._gather_amts[0] = 0
        # length doesn't change. Total sum increases by the number of tiles we have here, though.
        self.total_sum += self.length

    def pop_next_highest(self, leaveOne: bool = True) -> int:
        """Pops and returns the next highest, and leaves a 1 behind. Returns None if there are no gatherable amounts. Returns the raw value, not adjusted for the 1 left behind."""
        if self._gather_amt_max == 0:
            return 0

        amtLeft = self._gather_amts[self._gather_amt_max]
        if amtLeft <= 0:
            raise AssertionError(f'_gather_amt_max was {self._gather_amt_max}, however the count for that tile is {amtLeft}... Should never happen. Something is not correctly adjusting _gather_amt_max.')

        if leaveOne:
            self.append(1)

        oldMax = self._gather_amt_max
        self.remove_queued_gather_for_exact_unchecked(oldMax)

        return oldMax

    def peek_next_highest(self) -> int:
        """Not adjusted for the 1 army that would be left behind if gathered."""
        return self._gather_amt_max

    def pop_next_lowest(self) -> int:
        """
        Pop and return the smallest queued tile amount without leaving anything behind.

        @return: The removed tile size, or -1 when the queue has no entries.
        """
        if self.length == 0:
            return -1

        for tileSize, amount in enumerate(self._gather_amts):
            if amount <= 0:
                continue

            self.remove_queued_gather_for_exact_unchecked(tileSize)
            return tileSize

        return -1

    def remove_queued_gather_closest_to_amount(self, tileAmount: int, leaveOne: bool) -> int:
        """Returns the amount that was actually removed."""
        if self.length == 0:
            return 0

        bestMax = min(self._gather_amt_max, tileAmount)
        bestMin = bestMax - 1

        maxValid = bestMax <= self._gather_amt_max
        minValid = bestMin > -1
        toRemove = self._gather_amt_max

        amt = 0

        while maxValid or minValid:
            if maxValid:
                amt = self._gather_amts[bestMax]
                if amt > 0:
                    toRemove = bestMax
                    break
            if minValid:
                amt = self._gather_amts[bestMin]
                if amt > 0:
                    toRemove = bestMax
                    break

            bestMax += 1
            bestMin -= 1
            maxValid = bestMax <= self._gather_amt_max
            minValid = bestMin > 0

        if amt <= 0:
            logbook.error(f'Didnt find a tile to remove near {tileAmount}...')
            return -1

        if toRemove != tileAmount:
            logbook.info(
                f'RemoveGath: p{self.player} didnt have tile of tileAmount {tileAmount}, dropping {toRemove} from queue instead...?')

        minActionable = 1 if leaveOne else -1
        if toRemove > minActionable:
            self.remove_queued_gather_for_exact_unchecked(toRemove)
            if leaveOne:
                self.append(1)

        return toRemove

    def try_remove_queued_gather_for_exact_amount(self, tileAmount: int, leaveOne: bool) -> bool:
        if tileAmount > self._gather_amt_max:
            return False
        amt = self._gather_amts[tileAmount]
        if not amt:
            return False

        self.remove_queued_gather_for_exact_unchecked(toRemoveSize=tileAmount)
        if leaveOne:
            self.append(1)

        return True

    def reduce_excess_by_lowering_largest_tiles(self, amount: int) -> int:
        """
        Lower the largest queued tiles toward their baseline 1s and return the raw amount removed.

        Queued entries include each hidden tile's baseline army, so validation may only use this
        method to remove excess-over-one. It must never shrink the queue below one baseline army
        per represented hidden tile.

        @param amount: Maximum raw queue excess to remove.
        @return: Amount of raw queue excess actually removed.
        """
        if amount <= 0:
            return 0

        reduced = 0
        while reduced < amount:
            tileSize = self._gather_amt_max
            if tileSize <= 1 or self.get_count(tileSize) <= 0:
                break

            reduction = min(tileSize - 1, amount - reduced)
            self.remove_queued_gather_for_exact_unchecked(tileSize)
            self.append(tileSize - reduction)
            reduced += reduction

        return reduced

    def increase_excess_by_raising_smallest_tiles(self, amount: int) -> int:
        """
        Raise the smallest queued tiles and return the raw excess amount added.

        This is the inverse of reduce_excess_by_lowering_largest_tiles for score-validation
        corrections: when the mobile fog estimate was overcredited, the missing raw army is most
        likely still spread across ungathered hidden tiles rather than being immediately available
        on the largest tiles the opponent would have gathered first.

        @param amount: Maximum raw queue excess to add.
        @return: Amount of raw queue excess actually added.
        """
        if amount <= 0 or self.length == 0:
            return 0

        added = 0
        while added < amount:
            tileSize = 0
            for size in range(1, len(self._gather_amts)):
                if self._gather_amts[size] > 0:
                    tileSize = size
                    break
            if tileSize <= 0:
                break

            self.remove_queued_gather_for_exact_unchecked(tileSize)
            self.append(tileSize + 1)
            added += 1

        return added

    def as_tile_list(self, includeOnesAndZeros: bool = False) -> typing.List[int]:
        """Returns a list of gatherable tile amounts in order from largest to smallest."""
        l = []
        minAmt = 1
        if includeOnesAndZeros:
            minAmt = -1
        for tileSize in range(self._gather_amt_max, minAmt, -1):
            if tileSize >= len(self._gather_amts):
                continue
            amt = self._gather_amts[tileSize]
            if not amt:
                continue

            l.extend(tileSize for _ in range(amt))

        return l

    def get_count(self, tileSize: int) -> int:
        if tileSize >= len(self._gather_amts):
            return 0

        return self._gather_amts[tileSize]

    def get_or_create_count(self, tileSize: int) -> int:
        while tileSize >= len(self._gather_amts):
            self._gather_amts.append(0)

        return self._gather_amts[tileSize]

    def find_next_max_amount_under(self, tileSize: int) -> int:
        tileSize = tileSize - 1
        nextMaxSize = 0
        while tileSize > -1:
            if self._gather_amts[tileSize] > 0:
                nextMaxSize = tileSize
                break
            tileSize -= 1

        return nextMaxSize

    def remove_queued_gather_for_exact_unchecked(self, toRemoveSize: int):
        amt = self._gather_amts[toRemoveSize]
        self.length -= 1
        if amt > 0:
            if toRemoveSize > 1:
                self.gatherable_length -= 1
            self._gather_amts[toRemoveSize] = amt - 1
        else:
            logbook.error(f'remove_queued_gather_for_exact_unchecked would have triggered a negative amount for tile size {toRemoveSize}, amt was {amt}... Ignoring')
            return
            # raise AssertionError(f'Triggering negative amount for tile size {toRemoveSize}, amt was {amt}')

        self.total_sum -= toRemoveSize

        if amt == 1 and toRemoveSize == self._gather_amt_max:
            self._gather_amt_max = self.find_next_max_amount_under(self._gather_amt_max)


class TeamAttackData(object):
    def __init__(self, team: int, expectedAttackTurn: int, expectedEfficiency: float, expectedTrueEfficiency: float):
        """

        @param team:
        @param expectedAttackTurn: This should be the turn (in the cycle) of emergence PLUS the distance to our general of that emergence (so that our depth of fog vision doesn't affect the actual attack timing calculation).
        @param expectedEfficiency: This is the fog gather efficiency expected based on past attacks.
        @param expectedTrueEfficiency: This is the fog gather efficiency expected based on past attacks (of the True fog army total).
        """
        self.team: int = team
        self.expected_attack_cycle_turn: int = int(expectedAttackTurn)
        self.expected_efficiency: float = expectedEfficiency
        self.expected_true_efficiency: float = expectedTrueEfficiency
        self.actual_attack_cycle_turn: int = -1
        self.actual_true_efficiency: float = -1.0
        self.actual_efficiency: float = -1.0
        # self.army_fog_ratio: float = -1.0

    def serialize(self) -> str:
        return f'{{ t{self.team}: attk e{self.expected_attack_cycle_turn}/a{self.actual_attack_cycle_turn}, eff e{self.expected_efficiency:.6f}/a{self.actual_efficiency:.6f}, effTr e{self.expected_true_efficiency:.6f}/a{self.actual_true_efficiency:.6f} }}'

    def __str__(self) -> str:
        return f'{{ t{self.team}: attk e{self.expected_attack_cycle_turn}/a{self.actual_attack_cycle_turn}, eff e{self.expected_efficiency:.3f}/a{self.actual_efficiency:.3f}, effTr e{self.expected_true_efficiency:.3f}/a{self.actual_true_efficiency:.3f} }}'

    def __repr__(self) -> str:
        return str(self)

    @staticmethod
    def parse(input: str) -> TeamAttackData:
        data = TeamAttackData(0, 0, 0, 0)
        input = input.strip('{} t')

        split = input.split(' ')

        data.team = int(split[0].strip(':'))
        attkTurnSplit = split[2].split('/')
        data.expected_attack_cycle_turn = float(attkTurnSplit[0].strip('e'))
        data.actual_attack_cycle_turn = float(attkTurnSplit[1].strip('a,'))

        efficiencySplit = split[4].split('/')
        data.expected_efficiency = float(efficiencySplit[0].strip('e'))
        data.actual_efficiency = float(efficiencySplit[1].strip('a,'))

        efficiencyTrueSplit = split[6].split('/')
        data.expected_true_efficiency = float(efficiencyTrueSplit[0].strip('e'))
        data.actual_true_efficiency = float(efficiencyTrueSplit[1].strip('a,'))

        return data


class OpponentTracker(object):
    def __init__(self, map: MapBase, viewInfo: ViewInfo | None = None):
        self.outbound_emergence_notifications: typing.List[typing.Callable[[int, Tile, bool, int], None]] = []
        self.map: MapBase = map
        self.team_score_data_history: typing.List[typing.Dict[int, TeamStats | None]] = [{} for i in range(SAFE_PLAYERS_CAP)]
        self.targetPlayer: int = -1
        self.skip_this_turn: bool = False
        """Set to true when loading up a unit test so that the end of original turn stats are kept instead of running on top of those again."""

        self.current_team_scores: typing.List[TeamStats | None] = [map.get_team_stats_by_team_id(i) for i in range(max(map.unique_teams) + 2)]
        """Track the current (or during scan, last turn) data for diffing what happened since last turn"""

        self.last_team_scores: typing.List[TeamStats | None] = [None for i in range(SAFE_PLAYERS_CAP)]
        """Track the last (or during scan, two turns ago) data for diffing what happened since two turns ago, useful for things like city changes since army increments only tick on even turns."""

        self.team_cycle_stats_history: typing.List[typing.Dict[int, CycleStatsData | None]] = [None for i in range(SAFE_PLAYERS_CAP)]

        self.current_team_cycle_stats: typing.List[CycleStatsData] = [None for i in range(SAFE_PLAYERS_CAP)]

        self.assumed_player_average_tile_values: typing.List[float] = [0.0 for _ in map.players]
        """The assumed average value of land the player owns, used when looking at attacks that happen against the player in the fog, whether by us or someone else."""
        self.assumed_player_average_tile_values.append(0.0)

        self.team_attack_cycle_timings: typing.List[typing.List[TeamAttackData]] = [[TeamAttackData(t, 43, expectedEfficiency=0.5, expectedTrueEfficiency=0.5)] for t in range(max(map.team_ids_by_player_index) + 2)]
        """The turn the player / team attacked historically per cycle"""

        self.last_player_move_type: typing.List[PlayerMoveCategory | None] = [None for p in self.map.players]

        rawTeams = self.map.teams
        if rawTeams is None:
            rawTeams = [i for i, p in enumerate(self.map.players)]

        self._team_indexes = []
        """Lookup from the index in all our arrays per team, to the actual team integer value used by the map. So if the map has teams=[2, 7] then this array is [2, 7]? I think. I'm not even sure this is right, this seems pretty convoluted."""

        self._team_lookup_by_player: typing.List[int] = MapBase.get_teams_array(map)
        self._players_lookup_by_team: typing.List[typing.List[int]] = [[] for i in range(SAFE_PLAYERS_CAP)]

        self._gather_queues_new_by_player: typing.List[FogGatherQueue] = [FogGatherQueue(p.index) for p in self.map.players]

        self._pending_player_captures: typing.List[typing.Tuple[int, int]] = []
        """(capturee, capturer) pairs queued by notify_player_capture when a player_capture event
        fires between map updates; processed at the start of the next analyze_turn so the
        halved gather-queue / fog-pool transfer lands alongside the scoreboard changes."""

        self._players_killed_before_dead_flag: typing.Set[int] = set()
        """Players killed by a player_capture event whose Player.dead flag has not caught up yet on
        our map (the map only flips dead on the following score update). Treated as dead by
        calculate_team_fog_tile_data so their stale city/tile counts do not leak into team fog
        data during the analyze pass that processes the kill. Cleared at the end of analyze_turn."""

        self._emergences: typing.List[typing.Tuple[Tile, int, int]] = []
        self.current_largest_unresolved_emergence_by_player: typing.List[UnresolvedEmergenceData | None] = [None for p in self.map.players]
        self.largest_unresolved_emergence_history_by_player: typing.List[typing.Dict[int, UnresolvedEmergenceData]] = [{} for p in self.map.players]
        self.approximate_per_city_gather_distance: float = 6.0
        """This approximates how many gather turns a player needs to spend in the fog per city we allow them to 'gather' when judging fog risk."""
        self._revealed: typing.Set[Tile] = set()
        self._moves_into_fog: typing.List[Army] = []
        self._vision_losses: typing.Set[Tile] = set()
        self.view_info: ViewInfo | None = viewInfo

        # lastCycleTurn = self.get_last_cycle_end_turn()

        for team in self.map.unique_teams:
            for player in self.map.players:
                if player.team == team:
                    playerList = self._players_lookup_by_team[team]
                    playerList.append(player.index)
                    self._players_lookup_by_team[team] = playerList
                    self.assumed_player_average_tile_values[player.index] = 1.0
                    self.last_player_move_type[player.index] = PlayerMoveCategory.FogGather

            self.team_score_data_history[team] = {}
            teamPlayers = self.get_team_players(team)
            turn0Stats = CycleStatsData(team, teamPlayers)
            self.team_score_data_history[team][0] = TeamStats(0, 0, 0, len(turn0Stats.players), 0, 0, team, teamPlayers, teamPlayers, self.map.turn - 1, 0)
            self.current_team_cycle_stats[team] = turn0Stats
            self.team_cycle_stats_history[team] = {}
            self._team_indexes.append(team)
            self.current_team_scores[team] = None
            self.last_team_scores[team] = None

        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # and ::test_should_account_for_annihilated_army_before_ffa_capture_transfer - capture accounting
        # needs the pre-capture scoreboard frozen BEFORE the zeroed map update can be
        # analyzed, plus per-victim fog banks for capture text that arrives a turn late.
        self._capture_previous_scores: tuple[CapturePlayerScoreSnapshot, ...] = self._snapshot_capture_player_scores()
        self._capture_latest_scores: tuple[CapturePlayerScoreSnapshot, ...] | None = None
        self._capture_previous_turn: int = self.map.turn
        self._unresolved_player_captures: dict[int, CaptureFogSnapshot] = {}
        """Victim index -> frozen pre-zero fog snapshot, awaiting the capture text that identifies the killer."""
        self._completed_player_captures: set[tuple[int, int]] = set()
        """(capturee, capturer) pairs already transferred; repeated notifications are no-ops."""
        self._capture_placeholder_counts: list[int] = [0 for _ in self.map.players]
        """Per-player count of placeholder gather-queue 1s appended while a capture awaited its text."""
        self.last_capture_army_losses: dict[int, CaptureArmyLossEstimate] = {}
        """Victim index -> last conservative combat-loss interval computed at transfer time."""

    def _snapshot_capture_player_scores(self) -> tuple[CapturePlayerScoreSnapshot, ...]:
        """
        Reads primitive scoreboard/visibility fields for every player on the map in
        a single tile pass per player. visibleGeneralArmy is only populated when the
        player's general tile is known AND currently visible (a visible owned tile by
        definition); fogged or unknown generals contribute 0 so visible defense is
        never guessed.
        """
        snapshots: list[CapturePlayerScoreSnapshot] = []
        for player in self.map.players:
            visibleOwnedTiles = 0
            visibleCityOrGeneralTiles = 0
            for tile in player.tiles:
                if not tile.visible:
                    continue
                visibleOwnedTiles += 1
                if tile.isCity or tile.isGeneral:
                    visibleCityOrGeneralTiles += 1

            visibleGeneralArmy = 0
            # player.general can be a stale reference to a tile now owned by a
            # different player; only count it when the tile itself still belongs
            # to this player AND is visible.
            if (player.general is not None and player.general.player == player.index
                    and player.general.visible and visibleOwnedTiles > 0):
                visibleGeneralArmy = player.general.army

            snapshots.append(CapturePlayerScoreSnapshot(
                score=player.score,
                tiles=player.tileCount,
                cities=player.cityCount,
                visibleGeneralArmy=visibleGeneralArmy,
                visibleOwnedTiles=visibleOwnedTiles,
                fogCityCount=player.cityCount - visibleCityOrGeneralTiles))

        return tuple(snapshots)

    def _update_capture_previous_scores(self) -> None:
        """Advances the capture-accounting scoreboard baseline to the end of the current analyze pass."""
        if self._capture_latest_scores is not None:
            # map player fields cannot change during analyze_turn, so the scores
            # snapshot taken at the top of this pass are the end-of-pass baseline.
            self._capture_previous_scores = self._capture_latest_scores
            self._capture_latest_scores = None
        else:
            self._capture_previous_scores = self._snapshot_capture_player_scores()
        self._capture_previous_turn = self.map.turn

    def _snapshot_zero_score_transitions(self) -> None:
        """
        Freezes fog accounting for every player whose scoreboard just transitioned
        positive->0/0 tiles. Runs at the top of analyze_turn BEFORE pending captures
        process and BEFORE this turn's cycle stats can validate the zeroed pools into
        negatives, so a capture text arriving turns later still transfers the true
        pre-zero state. No capture identity is inferred; the first zero transition
        wins and repeats are ignored.
        """
        currentScores = self._snapshot_capture_player_scores()
        # player fields are static for the rest of this analyze pass, so these
        # scores double as the end-of-pass previous-scoreboard baseline.
        self._capture_latest_scores = currentScores
        completedCapturees = {capturee for capturee, _ in self._completed_player_captures}
        unresolvedWasEmpty = len(self._unresolved_player_captures) == 0
        placeholderCountsReset = False
        for player in self.map.players:
            previous = self._capture_previous_scores[player.index]
            if previous.score <= 0 or previous.tiles <= 0:
                continue
            if player.score != 0 or player.tileCount != 0:
                continue
            if player.index in completedCapturees or player.index in self._unresolved_player_captures:
                continue

            # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
            # placeholder-1 credits only live while a capture bank is unresolved;
            # a fresh batch after every bank was consumed must not inherit stale
            # counts that a later capture's removal pass could spend on real ones.
            if unresolvedWasEmpty and not placeholderCountsReset:
                self._capture_placeholder_counts = [0 for _ in self.map.players]
                placeholderCountsReset = True

            captureeTeam = self._team_lookup_by_player[player.index]
            captureeStats = self.current_team_cycle_stats[captureeTeam]
            if captureeStats is None:
                captureeStats = self.initialize_cycle_stats(captureeTeam)
                self.current_team_cycle_stats[captureeTeam] = captureeStats

            victimQueue = self.get_player_gather_queue(player.index)
            self._unresolved_player_captures[player.index] = CaptureFogSnapshot(
                captureTurn=self.map.turn,
                team=captureeTeam,
                queueAmounts={size: count for size, count in victimQueue.get_amount_dict().items()},
                fogArmy=captureeStats.approximate_fog_army_available_total,
                fogArmyTrue=captureeStats.approximate_fog_army_available_total_true,
                fogCityArmy=captureeStats.approximate_fog_city_army,
                fogCityCount=captureeStats.fog_city_count,
                previousScores=self._capture_previous_scores,
                finalScores=currentScores)
            logbook.info(
                f'OT_CAPTURE_SNAPSHOT turn={self.map.turn} victim=p{player.index} team={captureeTeam} '
                f'fogArmy={captureeStats.approximate_fog_army_available_total} '
                f'fogArmyTrue={captureeStats.approximate_fog_army_available_total_true} '
                f'fogCityArmy={captureeStats.approximate_fog_city_army} fogCityCount={captureeStats.fog_city_count} '
                f'queue={victimQueue.get_amount_dict()} prevScore={previous.score} prevTiles={previous.tiles}')

    def analyze_turn(self, targetPlayer: int):
        self.current_differential_vs_us_by_team: typing.Dict[int, CycleStatsData]
        self.targetPlayer = targetPlayer
        teamStatsNoneByTeam = {team: self.current_team_cycle_stats[team] is None for team in self._team_indexes}
        logbook.info(
            f'OT_ANALYZE_BEGIN turn={self.map.turn} targetPlayer={targetPlayer} '
            f'teamStatsNoneByTeam={teamStatsNoneByTeam}'
        )

        for player in self.map.players:
            # if we don't figure out anything else, then probably a fog gather. Default to that at start of each turn.
            self.last_player_move_type[player.index] = PlayerMoveCategory.FogGather

        # Tests: Tests/test_GeneralTrade.py - on a general-trade turn every
        # emergence/vision/reveal event involving the two swapped identities is
        # an artifact of the bulk transfer, not real enemy activity; drop them
        # before any team's heuristic handling runs (a non-traded team could
        # otherwise process an artifact event against missing team stats).
        # Tests: Tests/test_FfaGeneralTrade.py - filter against the union of
        # ALL traded pairs this turn, not just the compat first
        tradedPlayers = self.map.traded_players_this_turn
        if tradedPlayers:
            self._emergences = [
                (tile, emergingPlayer, emergence)
                for tile, emergingPlayer, emergence in self._emergences
                if emergingPlayer not in tradedPlayers
                and tile.player not in tradedPlayers
                and tile.delta.oldOwner not in tradedPlayers
                and tile.delta.newOwner not in tradedPlayers]
            self._vision_losses = {t for t in self._vision_losses if t.delta.oldOwner not in tradedPlayers and t.delta.newOwner not in tradedPlayers}
            self._revealed = {t for t in self._revealed if t.player not in tradedPlayers and t.delta.oldOwner not in tradedPlayers and t.delta.newOwner not in tradedPlayers}
            self._moves_into_fog = [army for army in self._moves_into_fog if army.player not in tradedPlayers]

        if self.skip_this_turn:
            self.skip_this_turn = False
            # Tests: Tests/test_GeneralTrade.py - a resume skip must not
            # suppress the exact trade reseed; the bulk swap is real knowledge
            # that still has to overwrite the stale queues this turn.
            if self.map.general_trades:
                for trade in self.map.general_trades:
                    for tradedPlayer in (trade.player, trade.opponent):
                        team = self._team_lookup_by_player[tradedPlayer]
                        stats = self.current_team_cycle_stats[team]
                        if stats is None:
                            stats = self.initialize_cycle_stats(team)
                            self.current_team_cycle_stats[team] = stats
                        self._reseed_general_trade_fog_state(stats)
            # Tests/test_FFA.py::FFATests.test_should_account_for_annihilated_army_before_ffa_capture_transfer
            # a resumed capture's text can arrive on the first post-load turn; the skip
            # pass must still advance the scoreboard baseline so the zero transition
            # and missed-bonus windows measure from real analyzed turns.
            self._update_capture_previous_scores()
            return

        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # freeze each player's fog accounting at their first positive->0/0 scoreboard
        # transition BEFORE pending captures run and BEFORE this turn's cycle stats can
        # validate the zeroed pools negative; late capture text then transfers this bank.
        self._snapshot_zero_score_transitions()

        # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_transfer_gather_queue_and_fog_pools_on_enemy_capture
        # enemy-vs-enemy captures transfer the victim's gather queue + fog pools
        # to the killer halved (the map halves every transferred tile's army),
        # and pre-marks the killer's move so the missing-move heuristic does not
        # misread the bulk land gain as one giant annihilating fog capture.
        self._process_pending_player_captures()

        # Tests: Tests/test_GeneralTrade.py - teams whose calculate_cycle_stats
        # early-returns (no cycle history yet) never reach the in-calculate
        # trade reseed; collect them for the post-loop fallback.
        tradeNoHistoryTeams: typing.List[int] = []

        for team in self._team_indexes:
            curTurnTeamScore = self.map.get_team_stats_by_team_id(team)

            # also was incrementing the gather tiles
            teamStats = self.calculate_cycle_stats(team, curTurnTeamScore)
            if teamStats is None and len(self.map.general_trades) > 0:
                tradeNoHistoryTeams.append(team)
            logbook.info(
                f'OT_ANALYZE_TEAM_STATS turn={self.map.turn} targetPlayer={targetPlayer} team={team} '
                f'calculatedStatsIsNone={teamStats is None} '
                f'previousStatsIsNone={self.current_team_cycle_stats[team] is None} '
                f'lastCycleEndTurn={self.get_last_cycle_end_turn()} '
                f'curTurnTeamScoreNone={curTurnTeamScore is None}'
            )
            # Tests/test_AllIn.py::AllInTests.test_should_stop_allinning_and_city_after_failed_attack__no_flags_450_repro:
            # Resume initialization can analyze a no-move turn before cycle history is available, so calculate_cycle_stats returns None. Preserve the initialized or deserialized current cycle stats instead of corrupting them.
            if teamStats is not None:
                self.current_team_cycle_stats[team] = teamStats

            if self.map.turn == 2:
                # fake the turn 0 data so we can do stuff in first cycle still.
                curTurnTeamScore.score -= curTurnTeamScore.cityCount
                self.team_score_data_history[team][0] = curTurnTeamScore

                curTurnTeamScore = self.map.get_team_stats_by_team_id(team)
            #
            # elif self.map.is_army_bonus_turn:
            #     # TODO why does this happen here, and not in calculate_cycle_stats?
            #     self._start_team_score_next_cycle(curTurnTeamScore, team, teamStats)

            self.last_team_scores[team] = self.current_team_scores[team]
            self.current_team_scores[team] = curTurnTeamScore

        # Tests: Tests/test_GeneralTrade.py - reseed the traded players' gather
        # queues + fog pools with the exact perfect-information trade outcome
        # for teams whose cycle stats early-returned without history (the
        # normal path reseeds inside calculate_cycle_stats instead).
        for team in tradeNoHistoryTeams:
            currentStats = self.current_team_cycle_stats[team]
            if currentStats is None:
                currentStats = self.initialize_cycle_stats(team)
                self.current_team_cycle_stats[team] = currentStats
            self._reseed_general_trade_fog_state(currentStats)

        self._emergences = []
        self._moves_into_fog = []
        self._revealed = set()
        self._vision_losses = set()
        # map.player.dead is expected to have caught up by the next analyze pass.
        self._players_killed_before_dead_flag.clear()

        self.recalculate_average_tile_values()
        teamStatsNoneByTeam = {team: self.current_team_cycle_stats[team] is None for team in self._team_indexes}
        logbook.info(
            f'OT_ANALYZE_END turn={self.map.turn} targetPlayer={targetPlayer} '
            f'teamStatsNoneByTeam={teamStatsNoneByTeam}'
        )

        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # the completed analyze pass becomes the previous-scoreboard baseline for the
        # next turn's zero-transition detection and missed-bonus window math.
        self._update_capture_previous_scores()

    def _start_team_score_next_cycle_and_record_efficiencies(self, curTurnTeamScore: TeamStats, team: int, teamStats: CycleStatsData | None):
        # do the final pass on the current cycle data and then start a new cycle.
        self.team_score_data_history[team][self.map.turn] = curTurnTeamScore
        expectedEfficiency = 0.9
        expectedTrueEfficiency = 0.85
        expectedAttackTurn = 40
        attackHist = self.team_attack_cycle_timings[team]
        curCycle = self.get_cycle_index()

        if curCycle > 1:
            start = max(1, curCycle - 4)
            numIncluded = 0
            sumAttackTurn = 0
            sumEfficiency = 0.0
            sumTrueEfficiency = 0.0
            for hist in attackHist[start:]:
                if hist.actual_attack_cycle_turn != -1:
                    numIncluded += 1
                    sumAttackTurn += hist.actual_attack_cycle_turn
                    sumEfficiency += hist.actual_efficiency
                    sumTrueEfficiency += hist.actual_true_efficiency

            if numIncluded > 0:
                expectedAttackTurn = sumAttackTurn / numIncluded
                expectedEfficiency = sumEfficiency / numIncluded
                expectedTrueEfficiency = sumTrueEfficiency / numIncluded

        probableLeftoverUngatheredTileArmyAmts = 0
        if teamStats is not None:
            self.team_cycle_stats_history[team][self.map.turn] = teamStats.clone()
            if self.map.turn > 99:
                oldTotal = teamStats.approximate_fog_army_available_total
                toReduceTo = round(0.96 * teamStats.approximate_fog_army_available_total + 0.49)
                diff = oldTotal - toReduceTo
                if diff > 0:
                    probableLeftoverUngatheredTileArmyAmts = diff
                    teamStats.approximate_fog_army_available_total = toReduceTo
                    self.view_info.add_info_line(f'Updated team {team} approx fog army from {oldTotal} to {teamStats.approximate_fog_army_available_total} (true total {teamStats.approximate_fog_army_available_total_true})')

        attackHist.append(TeamAttackData(
            team,
            expectedAttackTurn,
            expectedEfficiency,
            expectedTrueEfficiency
        ))

        if probableLeftoverUngatheredTileArmyAmts != 0:
            msgBase = f'ineffic rq{probableLeftoverUngatheredTileArmyAmts}'
            actions = []

            while probableLeftoverUngatheredTileArmyAmts > 0:
                for player in curTurnTeamScore.livingPlayers:
                    q = self._gather_queues_new_by_player[player]
                    qMax = q.cur_max_tile_size
                    toPutBackIntoRotation = min((qMax // 2) + 2, probableLeftoverUngatheredTileArmyAmts)
                    actualTile = q.remove_queued_gather_closest_to_amount(1, leaveOne=False)
                    if actualTile == -1:
                        continue
                    incorrectAmt = actualTile - 2
                    actualToQueue = toPutBackIntoRotation - incorrectAmt
                    actions.append(f'p{player} {actualTile}:{actualToQueue}')
                    probableLeftoverUngatheredTileArmyAmts -= actualToQueue
                    q.append(actualToQueue)

            self.view_info.add_info_line(f"{msgBase}: " + " | ".join(actions))

        self.view_info.add_info_line(f'Appended {team} attack history, len now {len(attackHist)}')

    def get_current_cycle_end_turn(self) -> int | None:
        """

        @return: The turn that the current cycle will end on.
        """
        remainingCycleTurns = 50 - self.map.turn % 50
        return self.map.turn + remainingCycleTurns

    def get_last_cycle_end_turn_raw(self, cyclesToGoBack: int = 0) -> int | None:
        """

        @param cyclesToGoBack: If greater than zero goes back that many EXTRA cycle ends.
        @return: The turn, or None if the turn is turn 0 or earlier.
        """

        cycleTurn = self.map.turn % 50
        if cycleTurn == 0:
            cyclesToGoBack += 1

        turn = self.map.turn - cycleTurn - 50 * cyclesToGoBack
        if turn < 0:
            return None

        return turn

    def get_last_cycle_end_turn(self, cyclesToGoBack: int = 0) -> int | None:
        """

        @param cyclesToGoBack: If greater than zero goes back that many EXTRA cycle ends.
        @return: The turn, or None if no data for that cycle OR if the turn is turn 0 or earlier.
        """

        turn = self.get_last_cycle_end_turn_raw(cyclesToGoBack)

        exampleTeamStats = self.team_score_data_history[self._team_indexes[0]]

        if exampleTeamStats.get(turn, None) is None:
            return None

        return turn

    def get_last_cycle_stats_per_team(self) -> typing.Dict[int, CycleStatsData]:
        lastCycleEndTurn = self.get_last_cycle_end_turn()
        ret = {}
        for team in self._team_indexes:
            lastCycleStats = self.team_cycle_stats_history[team].get(lastCycleEndTurn, None)
            ret[team] = lastCycleStats

        return ret

    def notify_emerged_army(self, tile: Tile, emergingPlayer: int, emergenceAmount: int):
        """
        Call this when an army emerges so that we can reduce the tracked expected fog gather amounts.

        @param tile:
        @param emergingPlayer:
        @param emergenceAmount:
        @return:
        """
        # Tests: Tests/test_GeneralTrade.py - on a general-trade turn an
        # "emergence" attributed to either traded player is a bulk-transfer
        # artifact, not real enemy activity; drop it here so later analysis
        # does not run general elimination heuristics on a swapped identity.
        # Tests: Tests/test_FfaGeneralTrade.py - the artifact filter covers
        # every traded pair this turn, not just the compat first
        if emergingPlayer in self.map.traded_players_this_turn:
            logbook.info(f'OppTrack NEM: dropping trade-artifact emergence {repr(tile)} p{emergingPlayer} amount {emergenceAmount}')
            return
        em = (tile, emergingPlayer, emergenceAmount)
        logbook.info(f'OppTrack NEM: queued {repr(em)}')
        self._emergences.append(em)

    def notify_unresolved_emerged_army(self, tile: Tile, emergingPlayer: int, emergenceAmount: int):
        existing = self.current_largest_unresolved_emergence_by_player[emergingPlayer]
        if existing is not None and existing.amount >= emergenceAmount:
            return

        self.current_largest_unresolved_emergence_by_player[emergingPlayer] = UnresolvedEmergenceData(emergenceAmount, tile)

    def get_last_attacked_from_locations(self, forPlayer: int, lastNRounds=1) -> typing.List[typing.Tuple[int, Tile] | None]:
        ret: typing.List[typing.Tuple[int, Tile] | None] = []
        currentEmergence = self.current_largest_unresolved_emergence_by_player[forPlayer]
        if currentEmergence is None:
            ret.append(None)
        else:
            ret.append((currentEmergence.amount, currentEmergence.tile))

        history = self.largest_unresolved_emergence_history_by_player[forPlayer]
        for cyclesToGoBack in range(lastNRounds - 1):
            cycleTurn = self.get_last_cycle_end_turn_raw(cyclesToGoBack)
            if cycleTurn is None:
                ret.append(None)
                continue

            historicalEmergence = history.get(cycleTurn, None)
            if historicalEmergence is None:
                ret.append(None)
            else:
                ret.append((historicalEmergence.amount, historicalEmergence.tile))

        return ret

    def get_last_attacked_from_location(self, forPlayer: int) -> typing.Tuple[int, Tile] | None:
        return self.get_last_attacked_from_locations(forPlayer, 1)[0]

    def notify_player_tile_revealed(self, tile: Tile):
        """
        Call this when a tile that was not previously owned by a team is revealed from fog as owned by that team.

        @param tile:
        @return:
        """
        logbook.info(f'OppTrack NV+: queued {repr(tile)}')

        self._revealed.add(tile)

    def notify_player_tile_vision_lost(self, tile: Tile):
        if tile.player >= 0:
            logbook.info(f'OppTrack NV-: queued {repr(tile)}')
            self._vision_losses.add(tile)

    def notify_tile_flipped_for_player(self, tile: Tile):
        # self._tile_flips.add(tile)
        pass # for now

    def notify_player_capture(self, capturee: int, capturer: int) -> None:
        """
        Queues an enemy-vs-enemy player capture for the next analyze_turn. The
        victim's land (and all army on it) transfers to the killer halved, so
        their gather-queue entries and shared fog pools must move at half value
        instead of being silently absorbed by army-total validation.

        @param capturee: index of the player whose general was captured.
        @param capturer: index of the player who captured them.
        """
        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # duplicate capture notifications (re-sent text, resumed pending state) must not
        # re-queue the pair or re-mark the kill; transfer idempotence is enforced by
        # _completed_player_captures in _process_pending_player_captures.
        pair = (capturee, capturer)
        if pair in self._pending_player_captures or pair in self._completed_player_captures:
            return
        self._players_killed_before_dead_flag.add(capturee)
        self._pending_player_captures.append(pair)

    def _process_pending_player_captures(self) -> None:
        """
        Applies queued enemy-vs-enemy player captures before the per-team
        heuristics run. Captures involving our team are skipped: us capturing
        needs no transfer (our own map is exact) and the killer's move is
        marked FogCapture so _check_missing_move does not misclassify the
        bulk land gain as a single annihilating fog capture of their own.

        Pairs whose victim scoreboard has not zeroed yet stay queued for a later
        analyze pass, already-completed pairs are ignored entirely, and each
        surviving pair transfers exactly once from the frozen pre-zero snapshot.
        """
        if len(self._pending_player_captures) == 0:
            return

        stillPending: list[tuple[int, int]] = []
        for capturee, capturer in self._pending_player_captures:
            if capturee < 0 or capturer < 0 or capturee == capturer:
                continue
            if capturee >= len(self.map.players) or capturer >= len(self.map.players):
                continue

            pair = (capturee, capturer)
            if pair in self._completed_player_captures:
                continue

            # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
            # capture text can arrive before the scoreboard zero update lands; keep the
            # pair queued until the victim is actually at 0 score / 0 tiles so the
            # transfer never runs against stale pre-zero scores.
            captureePlayer = self.map.players[capturee]
            if captureePlayer.score != 0 or captureePlayer.tileCount != 0:
                stillPending.append(pair)
                continue

            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_transfer_gather_queue_and_fog_pools_on_enemy_capture
            # player.dead lags a turn behind the capture event on our map, so
            # without removing the dead capturee from their team stats players
            # the per-player handlers (_check_missing_move under-attack
            # assumptions, queued _emergences / _moves_into_fog, reveals, vision
            # losses) still execute for them this turn and corrupt the zeroed
            # pools / the killer's fresh queue. Reassign rather than mutate:
            # CycleStatsData shares the list with _players_lookup_by_team.
            captureeTeam = self._team_lookup_by_player[capturee]
            captureeStats = self.current_team_cycle_stats[captureeTeam]
            if captureeStats is not None:
                captureeStats.players = [pIdx for pIdx in captureeStats.players if pIdx != capturee]

            if self.map.is_player_on_team_with(capturer, self.map.player_index) or self.map.is_player_on_team_with(capturee, capturer):
                self._completed_player_captures.add(pair)
                self._unresolved_player_captures.pop(capturee, None)
                continue

            snapshot = self._unresolved_player_captures.get(capturee)
            if snapshot is not None:
                # restore the frozen pre-zero bank immediately before transfer so the
                # spy boundary and the halving math both read true pre-zero values and
                # shared team pools of a partially surviving team stay untouched.
                self._restore_capture_fog_snapshot(capturee, snapshot)
                self._remove_capture_placeholder_ones(capturee, capturer, snapshot)
            else:
                logbook.warn(f'p{capturer} captured p{capturee} with no frozen fog snapshot; transferring live pools')

            self._transfer_captured_player_fog_state(capturee, capturer)
            self._completed_player_captures.add(pair)
            self._unresolved_player_captures.pop(capturee, None)

        self._pending_player_captures = stillPending

        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # once every frozen bank is consumed the placeholder credits that funded
        # them are spent; leaving them set would let a future capture's removal
        # pass eat legitimate size-1 gather entries for unrelated land.
        if len(self._unresolved_player_captures) == 0:
            self._capture_placeholder_counts = [0 for _ in self.map.players]

    def _is_team_scoreboard_dead(self, team: int) -> bool:
        """Returns true when every player on the team is at 0 score / 0 tiles on the live scoreboard."""
        teamScores = self.map.get_team_stats_by_team_id(team)
        return teamScores.score == 0 and teamScores.tileCount == 0

    def _restore_capture_fog_snapshot(self, capturee: int, snapshot: CaptureFogSnapshot) -> None:
        """
        Writes the frozen pre-zero gather queue back onto the victim and, only when
        the victim's whole team is dead on the scoreboard, restores the shared fog
        pools too (a surviving teammate keeps the live shared pools). Runs right
        before _transfer_captured_player_fog_state so transfer spies observe the
        correct pre-zero state.
        """
        victimQueue = self.get_player_gather_queue(capturee)
        for tileSize, _ in victimQueue.get_amount_dict().items():
            victimQueue.set_amount_for_size(tileSize, 0)
        for tileSize, count in snapshot.queueAmounts.items():
            victimQueue.set_amount_for_size(tileSize, count)

        captureeStats = self.current_team_cycle_stats[snapshot.team]
        if captureeStats is None:
            captureeStats = self.initialize_cycle_stats(snapshot.team)
            self.current_team_cycle_stats[snapshot.team] = captureeStats

        if self._is_team_scoreboard_dead(snapshot.team):
            captureeStats.approximate_fog_army_available_total = snapshot.fogArmy
            captureeStats.approximate_fog_army_available_total_true = snapshot.fogArmyTrue
            captureeStats.approximate_fog_city_army = snapshot.fogCityArmy
            captureeStats.fog_city_count = snapshot.fogCityCount

    def _remove_capture_placeholder_ones(self, capturee: int, capturer: int, snapshot: CaptureFogSnapshot) -> None:
        """
        Removes placeholder gather-queue 1s the killer's missing-tile check appended
        for land that was already inherited by the pending capture. Only runs once
        the zero update has actually been analyzed (_capture_previous_turn >=
        captureTurn); normal-order captures skip it entirely. Removal is capped by
        the victim's inherited fog non-city tile count and the killer's actual
        count of size-1 entries so legitimate small tiles are never eaten.
        """
        if self._capture_previous_turn < snapshot.captureTurn:
            return

        previousVictim = snapshot.previousScores[capturee]
        inheritedFogNonCityCount = max(0, previousVictim.tiles - previousVictim.visibleOwnedTiles - snapshot.fogCityCount)
        killerQueue = self.get_player_gather_queue(capturer)
        recorded = self._capture_placeholder_counts[capturer]
        toRemove = min(recorded, inheritedFogNonCityCount, killerQueue.get_count(1))
        if toRemove <= 0:
            return

        killerQueue.set_amount_for_size(1, killerQueue.get_count(1) - toRemove)
        self._capture_placeholder_counts[capturer] = recorded - toRemove
        logbook.info(
            f'OT_CAPTURE_PLACEHOLDERS turn={self.map.turn} p{capturer} removed {toRemove} '
            f'placeholder 1s for p{capturee} capture (recorded {recorded}, inheritedFogNonCity {inheritedFogNonCityCount})')

    def _transfer_captured_player_fog_state(self, capturee: int, capturer: int) -> None:
        """
        Moves the victim's gather-queue entries to the killer halved (the map
        applies `army - army // 2` to every transferred tile) and moves the
        surviving fog pools to the killer's team stats when the victim's team
        fully died. Combat annihilated on the capture move is subtracted from the
        frozen pools BEFORE halving via the conservative loss interval, bonus
        ticks the dead-window analyzes already passed are added back, and the
        killer is marked as having made a fog capture move this turn.

        @param capturee: index of the captured (now dead) player.
        @param capturer: index of the capturing player.
        """
        captureeTeam = self._team_lookup_by_player[capturee]
        capturerTeam = self._team_lookup_by_player[capturer]
        captureeStats = self.current_team_cycle_stats[captureeTeam]
        capturerStats = self.current_team_cycle_stats[capturerTeam]
        if captureeStats is None:
            captureeStats = self.initialize_cycle_stats(captureeTeam)
            self.current_team_cycle_stats[captureeTeam] = captureeStats
        if capturerStats is None:
            capturerStats = self.initialize_cycle_stats(capturerTeam)
            self.current_team_cycle_stats[capturerTeam] = capturerStats

        snapshot = self._unresolved_player_captures.get(capturee)

        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # bonus ticks that elapsed between the frozen capture turn and the last
        # completed analyze were already processed while the victim's land was
        # still unattributed; each inherited tile missed `missedArmyBonuses`
        # army-bonus increments and each inherited fog city missed both bonus
        # kinds, so they are added back exactly once here (zero for normal
        # before-update ordering where prevTurn < captureTurn).
        missedCityBonuses = 0
        missedArmyBonuses = 0
        if snapshot is not None and self._capture_previous_turn >= snapshot.captureTurn:
            missedCityBonuses = self._capture_previous_turn // 2 - (snapshot.captureTurn - 1) // 2
            missedArmyBonuses = self._capture_previous_turn // 50 - (snapshot.captureTurn - 1) // 50

        lossEstimate: CaptureArmyLossEstimate | None = None
        fogTransfer: CaptureFogPoolTransfer
        if snapshot is not None:
            # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
            # and ::test_should_account_for_annihilated_army_before_ffa_capture_transfer -
            # other players may also have fought this update, so the closed
            # victim<->killer pair bound is not conservative: widen it by every
            # third-party score deficit and by the killer's unobservable income
            # range from the frozen scoreboard tuples only (never the true map).
            uncertainty = get_capture_score_uncertainty(
                previousScores=snapshot.previousScores,
                finalScores=snapshot.finalScores,
                captureTurn=snapshot.captureTurn,
                victim=capturee,
                killer=capturer)
            previousVictim = snapshot.previousScores[capturee]
            # the estimator's visibleDefense is a PROVEN physical floor only; the
            # victim's general stack could have vacated before the kill, so 0 is
            # passed here. The same stack still credits the pool helper below:
            # assuming it was all annihilated can only shrink the fog deduction.
            visibleDefense = previousVictim.visibleGeneralArmy
            lossEstimate = estimate_capture_army_loss(
                victimScore=previousVictim.score,
                victimTiles=previousVictim.tiles,
                killerScoreBefore=snapshot.previousScores[capturer].score,
                killerScoreAfter=snapshot.finalScores[capturer].score,
                killerIncome=uncertainty.killerIncomeMinimum,
                visibleDefense=0,
                otherPlayerArmyLossBudget=uncertainty.otherPlayerArmyLossBudget,
                killerIncomeUpper=uncertainty.killerIncomeMaximum)
            self.last_capture_army_losses[capturee] = lossEstimate
            fogTransfer = get_capture_fog_pool_transfer(
                fogArmy=captureeStats.approximate_fog_army_available_total,
                fogArmyTrue=captureeStats.approximate_fog_army_available_total_true,
                fogCityArmy=captureeStats.approximate_fog_city_army,
                annihilatedArmy=lossEstimate.assumed,
                visibleDefense=visibleDefense)
            if not lossEstimate.consistent:
                logbook.warn(
                    f'CAPTURE_ARMY_LOSS_INCONSISTENT turn={self.map.turn} victim=p{capturee} killer=p{capturer} '
                    f'victimScore={previousVictim.score} victimTiles={previousVictim.tiles} '
                    f'killerBefore={snapshot.previousScores[capturer].score} '
                    f'killerAfter={snapshot.finalScores[capturer].score} '
                    f'income={uncertainty.killerIncomeMinimum}..{uncertainty.killerIncomeMaximum} '
                    f'otherLossBudget={uncertainty.otherPlayerArmyLossBudget} '
                    f'loss={lossEstimate.minimum}..{lossEstimate.maximum} assumed={lossEstimate.assumed}')
            logbook.info(
                f'CAPTURE_ARMY_LOSS turn={self.map.turn} victim=p{capturee} killer=p{capturer} '
                f'victimScore={previousVictim.score} victimTiles={previousVictim.tiles} '
                f'killerBefore={snapshot.previousScores[capturer].score} killerAfter={snapshot.finalScores[capturer].score} '
                f'income={uncertainty.killerIncomeMinimum}..{uncertainty.killerIncomeMaximum} '
                f'otherLossBudget={uncertainty.otherPlayerArmyLossBudget} '
                f'visibleDefense={visibleDefense} loss={lossEstimate.minimum}..{lossEstimate.maximum} '
                f'assumed={lossEstimate.assumed} consistent={lossEstimate.consistent} '
                f'transfer city={fogTransfer.cityArmyTransferred} fog={fogTransfer.gatheredArmyTransferred} '
                f'true={fogTransfer.gatheredArmyTrueTransferred}')
        else:
            # no frozen bank (e.g. resume edge): halve live pools with zero assumed combat
            fogTransfer = get_capture_fog_pool_transfer(
                fogArmy=captureeStats.approximate_fog_army_available_total,
                fogArmyTrue=captureeStats.approximate_fog_army_available_total_true,
                fogCityArmy=captureeStats.approximate_fog_city_army,
                annihilatedArmy=0,
                visibleDefense=0)

        victimQueue = self.get_player_gather_queue(capturee)
        killerQueue = self.get_player_gather_queue(capturer)
        victimAmounts = victimQueue.get_amount_dict()
        for tileSize, count in victimAmounts.items():
            halvedSize = tileSize - tileSize // 2 + missedArmyBonuses
            if count > 0:
                killerQueue.set_amount_for_size(halvedSize, killerQueue.get_count(halvedSize) + count)
            victimQueue.set_amount_for_size(tileSize, 0)

        # the shared team pools describe army sitting on the victim's land; combat
        # is removed first, survivors halve, and the result follows the tiles - but
        # only when the victim's whole team died (a surviving teammate keeps the
        # pooled estimate attributable). All three victim pools are zeroed
        # unconditionally so stale negative values cannot survive the transfer.
        if self._is_team_scoreboard_dead(captureeTeam):
            cityArmyTransferred = fogTransfer.cityArmyTransferred
            if snapshot is not None and missedCityBonuses + missedArmyBonuses > 0:
                cityArmyTransferred += snapshot.fogCityCount * (missedCityBonuses + missedArmyBonuses)
            capturerStats.approximate_fog_army_available_total += fogTransfer.gatheredArmyTransferred
            capturerStats.approximate_fog_army_available_total_true += fogTransfer.gatheredArmyTrueTransferred
            capturerStats.approximate_fog_city_army += cityArmyTransferred
            captureeStats.approximate_fog_army_available_total = 0
            captureeStats.approximate_fog_army_available_total_true = 0
            captureeStats.approximate_fog_city_army = 0

        logbook.info(f'p{capturer} captured p{capturee}: transferred halved gather queue {victimAmounts} -> {killerQueue.get_amount_dict()}, fog pools now {capturerStats.approximate_fog_army_available_total}/{capturerStats.approximate_fog_city_army}')

        self.last_player_move_type[capturer] = PlayerMoveCategory.FogCapture
        if self.map.players[capturer].last_move is None:
            capturerStats.moves_spent_capturing_fog_tiles += 1

    def dump_to_string_data(self) -> str:
        data = []

        for team in self._team_indexes:
            stats = self.current_team_cycle_stats[team]
            if stats is not None:
                data.append(f'ot_{team}_stats_moves_spent_capturing_fog_tiles={stats.moves_spent_capturing_fog_tiles}')
                data.append(f'ot_{team}_stats_moves_spent_capturing_visible_tiles={stats.moves_spent_capturing_visible_tiles}')
                data.append(f'ot_{team}_stats_moves_spent_gathering_fog_tiles={stats.moves_spent_gathering_fog_tiles}')
                data.append(f'ot_{team}_stats_moves_spent_gathering_visible_tiles={stats.moves_spent_gathering_visible_tiles}')
                data.append(f'ot_{team}_stats_moves_spent_gathering_neutral_city_capture={stats.moves_spent_gathering_neutral_city_capture}')
                data.append(f'ot_{team}_stats_neutral_city_army_spent={stats.neutral_city_army_spent}')
                data.append(f'ot_{team}_stats_approximate_army_gathered_this_cycle={stats.approximate_army_gathered_this_cycle}')
                data.append(f'ot_{team}_stats_army_annihilated_visible={stats.army_annihilated_visible}')
                data.append(f'ot_{team}_stats_army_annihilated_fog={stats.army_annihilated_fog}')
                data.append(f'ot_{team}_stats_army_annihilated_total={stats.army_annihilated_total}')
                data.append(f'ot_{team}_stats_approximate_fog_army_available_total={stats.approximate_fog_army_available_total}')
                data.append(f'ot_{team}_stats_approximate_fog_army_available_total_true={stats.approximate_fog_army_available_total_true}')
                data.append(f'ot_{team}_stats_number_assumed_two_expansions_that_may_be_fog_distance={stats.number_assumed_two_expansions_that_may_be_fog_distance}')
                data.append(f'ot_{team}_stats_approximate_fog_city_army={stats.approximate_fog_city_army}')

        tileCountsByPlayer = self.get_all_player_fog_tile_count_dict()

        for player, tileCounts in tileCountsByPlayer.items():
            if player == self.map.player_index or player in self.map.teammates:
                continue
            playerFogSubtext = "|".join([f'{n}x{tileSize}' for tileSize, n in sorted(tileCounts.items(), reverse=True)])
            data.append(f'ot_{PLAYER_CHAR_BY_INDEX[player]}_tcs={playerFogSubtext}')

        for player in self.map.players:
            if player.index == self.map.player_index or player.index in self.map.teammates:
                continue

            currentEmergence = self.current_largest_unresolved_emergence_by_player[player.index]
            if currentEmergence is not None:
                data.append(f'ot_{PLAYER_CHAR_BY_INDEX[player.index]}_current_largest_unresolved_emergence={currentEmergence.serialize()}')

            historicalEmergences = []
            sortedHistoricalEmergences = sorted(self.largest_unresolved_emergence_history_by_player[player.index].items(), reverse=True)
            for turn, emergenceData in sortedHistoricalEmergences[:UNRESOLVED_EMERGENCE_HISTORY_ROUNDS_TO_SERIALIZE]:
                historicalEmergences.append(f'{turn}:{emergenceData.serialize()}')
            if len(historicalEmergences) > 0:
                data.append(f'ot_{PLAYER_CHAR_BY_INDEX[player.index]}_largest_unresolved_emergence_history={"|".join(historicalEmergences)}')

        for i in range(3):
            cycleTurn = self.get_last_cycle_end_turn(cyclesToGoBack=i)
            for team in self._team_indexes:
                score = self.team_score_data_history[team].get(cycleTurn, None)
                if score is not None:
                    data.append(f'ot_{team}_c_{cycleTurn}_tileCount={score.tileCount}')
                    data.append(f'ot_{team}_c_{cycleTurn}_score={score.score}')
                    data.append(f'ot_{team}_c_{cycleTurn}_standingArmy={score.standingArmy}')
                    data.append(f'ot_{team}_c_{cycleTurn}_cityCount={score.cityCount}')
                    data.append(f'ot_{team}_c_{cycleTurn}_fightingDiff={score.fightingDiff}')
                    data.append(f'ot_{team}_c_{cycleTurn}_unexplainedTileDelta={score.unexplainedTileDelta}')

                stats = self.team_cycle_stats_history[team].get(cycleTurn, None)
                if stats is not None:
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_moves_spent_capturing_fog_tiles={stats.moves_spent_capturing_fog_tiles}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_moves_spent_capturing_visible_tiles={stats.moves_spent_capturing_visible_tiles}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_fog_tiles={stats.moves_spent_gathering_fog_tiles}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_visible_tiles={stats.moves_spent_gathering_visible_tiles}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_neutral_city_capture={stats.moves_spent_gathering_neutral_city_capture}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_neutral_city_army_spent={stats.neutral_city_army_spent}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_approximate_army_gathered_this_cycle={stats.approximate_army_gathered_this_cycle}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_army_annihilated_visible={stats.army_annihilated_visible}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_army_annihilated_fog={stats.army_annihilated_fog}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_army_annihilated_total={stats.army_annihilated_total}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_army_available_total={stats.approximate_fog_army_available_total}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_army_available_total_true={stats.approximate_fog_army_available_total_true}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_number_assumed_two_expansions_that_may_be_fog_distance={stats.number_assumed_two_expansions_that_may_be_fog_distance}')
                    data.append(f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_city_army={stats.approximate_fog_city_army}')

        curCycle = self.get_cycle_index()
        for team, hist in enumerate(self.team_attack_cycle_timings):
            for i in range(0, 6):
                cycle = curCycle - i
                if cycle < 0:
                    break

                if cycle >= len(hist):
                    continue

                cycleTurn = self.get_last_cycle_end_turn(cyclesToGoBack=i)
                data.append(f'ot_{team}_ah_{cycleTurn}={hist[cycle].serialize()}')

        data.append(f'ot_capture_state={self._serialize_capture_state()}')

        return '\n'.join(data)

    def _serialize_capture_state(self) -> str:
        """
        Packs all capture-accounting resume state into one compact JSON value:
        the previous-scoreboard baseline, unresolved pre-zero fog banks,
        completed capture pairs, placeholder-1 counts, last loss estimates and
        still-pending capture notifications.
        """
        state = {
            'prev_scores': [score.to_dict() for score in self._capture_previous_scores],
            'prev_turn': self._capture_previous_turn,
            'unresolved': {str(playerIdx): snapshot.to_dict() for playerIdx, snapshot in self._unresolved_player_captures.items()},
            'completed': [[capturee, capturer] for capturee, capturer in self._completed_player_captures],
            'placeholder_counts': list(self._capture_placeholder_counts),
            'last_losses': {
                str(playerIdx): {
                    'minimum': estimate.minimum,
                    'maximum': estimate.maximum,
                    'assumed': estimate.assumed,
                    'consistent': estimate.consistent,
                }
                for playerIdx, estimate in self.last_capture_army_losses.items()
            },
            'pending': [[capturee, capturer] for capturee, capturer in self._pending_player_captures],
        }
        return json.dumps(state, separators=(',', ':'))

    def _deserialize_capture_state(self, state: dict[str, typing.Any]) -> None:
        """
        Rebuilds the typed capture-accounting state from the ot_capture_state JSON
        boundary. A PRESENT state must carry every section at exact shape - a
        malformed dump raises instead of silently inventing missing banks or
        scoreboard baselines. Only a wholly absent ot_capture_state key (older
        fixtures) falls back to constructor/current-map defaults in the caller.
        """
        self._capture_previous_scores = tuple(
            CapturePlayerScoreSnapshot.from_dict(score) for score in state['prev_scores'])
        if len(self._capture_previous_scores) != len(self.map.players):
            raise ValueError(
                f'ot_capture_state prev_scores length {len(self._capture_previous_scores)} '
                f'!= player count {len(self.map.players)}')
        self._capture_previous_turn = int(state['prev_turn'])

        self._unresolved_player_captures = {
            int(playerIdx): CaptureFogSnapshot.from_dict(snapshot)
            for playerIdx, snapshot in state['unresolved'].items()
        }

        self._completed_player_captures = {
            (int(capturee), int(capturer)) for capturee, capturer in state['completed']
        }

        placeholderRaw = state['placeholder_counts']
        if len(placeholderRaw) != len(self.map.players):
            raise ValueError(
                f'ot_capture_state placeholder_counts length {len(placeholderRaw)} '
                f'!= player count {len(self.map.players)}')
        self._capture_placeholder_counts = [int(count) for count in placeholderRaw]

        self.last_capture_army_losses = {
            int(playerIdx): CaptureArmyLossEstimate(
                minimum=int(estimate['minimum']),
                maximum=int(estimate['maximum']),
                assumed=int(estimate['assumed']),
                consistent=bool(estimate['consistent']))
            for playerIdx, estimate in state['last_losses'].items()
        }

        self._pending_player_captures = [
            (int(capturee), int(capturer)) for capturee, capturer in state['pending']
        ]

    def load_from_map_data(self, data: typing.Dict[str, str]):
        teamStatsNoneByTeam = {team: self.current_team_cycle_stats[team] is None for team in self._team_indexes}
        logbook.info(
            f'OT_LOAD_BEGIN turn={self.map.turn} teamIndexes={self._team_indexes} '
            f'teamStatsNoneByTeam={teamStatsNoneByTeam}'
        )
        for c in range(self.get_cycle_index()):
            for t, hist in enumerate(self.team_attack_cycle_timings):
                hist.append(TeamAttackData(t, 0, 0.0, 0.0))

        for i in range(6):
            cycleTurn = self.get_last_cycle_end_turn_raw(cyclesToGoBack=i)
            if cycleTurn is None:
                break
            for team in self._team_indexes:
                teamPlayers = self.get_team_players(team)
                teamScore = TeamStats(0, 0, 0, 0, 0, 0, team, teamPlayers, teamPlayers, 0, 0)
                self.team_score_data_history[team][cycleTurn] = teamScore
                if f'ot_{team}_c_{cycleTurn}_tileCount' in data:
                    teamScore.tileCount = int(data[f'ot_{team}_c_{cycleTurn}_tileCount'])
                    teamScore.score = int(data[f'ot_{team}_c_{cycleTurn}_score'])
                    teamScore.standingArmy = int(data[f'ot_{team}_c_{cycleTurn}_standingArmy'])
                    teamScore.cityCount = int(data[f'ot_{team}_c_{cycleTurn}_cityCount'])
                    teamScore.fightingDiff = int(data[f'ot_{team}_c_{cycleTurn}_fightingDiff'])
                    teamScore.unexplainedTileDelta = int(data[f'ot_{team}_c_{cycleTurn}_unexplainedTileDelta'])

                if f'ot_{team}_c_{cycleTurn}_stats_moves_spent_capturing_fog_tiles' in data:
                    stats = CycleStatsData(team, teamPlayers)
                    stats.moves_spent_capturing_fog_tiles = int(data[f'ot_{team}_c_{cycleTurn}_stats_moves_spent_capturing_fog_tiles'])
                    stats.moves_spent_capturing_visible_tiles = int(data[f'ot_{team}_c_{cycleTurn}_stats_moves_spent_capturing_visible_tiles'])
                    stats.moves_spent_gathering_fog_tiles = int(data[f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_fog_tiles'])
                    stats.moves_spent_gathering_visible_tiles = int(data[f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_visible_tiles'])
                    if f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_neutral_city_capture' in data:
                        stats.moves_spent_gathering_neutral_city_capture = int(data[f'ot_{team}_c_{cycleTurn}_stats_moves_spent_gathering_neutral_city_capture'])
                    elif f'ot_{team}_c_{cycleTurn}_stats_neutral_city_capture_gather_time' in data:
                        stats.moves_spent_gathering_neutral_city_capture = int(math.ceil(float(data[f'ot_{team}_c_{cycleTurn}_stats_neutral_city_capture_gather_time'])))
                    if f'ot_{team}_c_{cycleTurn}_stats_neutral_city_army_spent' in data:
                        stats.neutral_city_army_spent = int(data[f'ot_{team}_c_{cycleTurn}_stats_neutral_city_army_spent'])
                    stats.approximate_army_gathered_this_cycle = int(data[f'ot_{team}_c_{cycleTurn}_stats_approximate_army_gathered_this_cycle'])
                    stats.army_annihilated_visible = int(data[f'ot_{team}_c_{cycleTurn}_stats_army_annihilated_visible'])
                    stats.army_annihilated_fog = int(data[f'ot_{team}_c_{cycleTurn}_stats_army_annihilated_fog'])
                    stats.army_annihilated_total = int(data[f'ot_{team}_c_{cycleTurn}_stats_army_annihilated_total'])
                    stats.approximate_fog_army_available_total = int(data[f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_army_available_total'])
                    if f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_army_available_total_true' in data:
                        stats.approximate_fog_army_available_total_true = int(data[f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_army_available_total_true'])
                    else:
                        stats.approximate_fog_army_available_total_true = int(data[f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_army_available_total'])
                    if f'ot_{team}_c_{cycleTurn}_stats_number_assumed_two_expansions_that_may_be_fog_distance' in data:
                        stats.number_assumed_two_expansions_that_may_be_fog_distance = int(data[f'ot_{team}_c_{cycleTurn}_stats_number_assumed_two_expansions_that_may_be_fog_distance'])
                    else:
                        stats.number_assumed_two_expansions_that_may_be_fog_distance = stats.moves_spent_capturing_fog_tiles
                    stats.approximate_fog_city_army = int(data[f'ot_{team}_c_{cycleTurn}_stats_approximate_fog_city_army'])
                    self.team_cycle_stats_history[team][cycleTurn] = stats

                if f'ot_{team}_ah_{cycleTurn}' in data:
                    self.team_attack_cycle_timings[team][self.get_cycle_index(cycleTurn - 1)] = TeamAttackData.parse(data[f'ot_{team}_ah_{cycleTurn}'])

        for team in self._team_indexes:
            stats = self.current_team_cycle_stats[team]
            if stats is None:
                stats = CycleStatsData(team, self.get_team_players(team))
                self.current_team_cycle_stats[team] = stats
            logbook.info(
                f'OT_LOAD_CURRENT_STATS_TEAM turn={self.map.turn} team={team} '
                f'hasSerializedCurrentStats={f"ot_{team}_stats_moves_spent_capturing_fog_tiles" in data} '
                f'statsIsNoneAfterInit={self.current_team_cycle_stats[team] is None}'
            )
            if f'ot_{team}_stats_moves_spent_capturing_fog_tiles' in data:
                stats.moves_spent_capturing_fog_tiles = int(data[f'ot_{team}_stats_moves_spent_capturing_fog_tiles'])
                stats.moves_spent_capturing_visible_tiles = int(data[f'ot_{team}_stats_moves_spent_capturing_visible_tiles'])
                stats.moves_spent_gathering_fog_tiles = int(data[f'ot_{team}_stats_moves_spent_gathering_fog_tiles'])
                stats.moves_spent_gathering_visible_tiles = int(data[f'ot_{team}_stats_moves_spent_gathering_visible_tiles'])
                if f'ot_{team}_stats_moves_spent_gathering_neutral_city_capture' in data:
                    stats.moves_spent_gathering_neutral_city_capture = int(data[f'ot_{team}_stats_moves_spent_gathering_neutral_city_capture'])
                elif f'ot_{team}_stats_neutral_city_capture_gather_time' in data:
                    stats.moves_spent_gathering_neutral_city_capture = int(math.ceil(float(data[f'ot_{team}_stats_neutral_city_capture_gather_time'])))
                if f'ot_{team}_stats_neutral_city_army_spent' in data:
                    stats.neutral_city_army_spent = int(data[f'ot_{team}_stats_neutral_city_army_spent'])
                stats.approximate_army_gathered_this_cycle = int(data[f'ot_{team}_stats_approximate_army_gathered_this_cycle'])
                stats.army_annihilated_visible = int(data[f'ot_{team}_stats_army_annihilated_visible'])
                stats.army_annihilated_fog = int(data[f'ot_{team}_stats_army_annihilated_fog'])
                stats.army_annihilated_total = int(data[f'ot_{team}_stats_army_annihilated_total'])
                stats.approximate_fog_army_available_total = int(data[f'ot_{team}_stats_approximate_fog_army_available_total'])
                if f'ot_{team}_stats_approximate_fog_army_available_total_true' in data:
                    stats.approximate_fog_army_available_total_true = int(data[f'ot_{team}_stats_approximate_fog_army_available_total_true'])
                else:
                    stats.approximate_fog_army_available_total_true = int(data[f'ot_{team}_stats_approximate_fog_army_available_total'])
                if f'ot_{team}_stats_number_assumed_two_expansions_that_may_be_fog_distance' in data:
                    stats.number_assumed_two_expansions_that_may_be_fog_distance = int(data[f'ot_{team}_stats_number_assumed_two_expansions_that_may_be_fog_distance'])
                else:
                    stats.number_assumed_two_expansions_that_may_be_fog_distance = stats.moves_spent_capturing_fog_tiles
                stats.approximate_fog_city_army = int(data[f'ot_{team}_stats_approximate_fog_city_army'])
                logbook.info(
                    f'OT_LOAD_CURRENT_STATS_VALUES turn={self.map.turn} team={team} '
                    f'fogArmy={stats.approximate_fog_army_available_total} '
                    f'fogArmyTrue={stats.approximate_fog_army_available_total_true} '
                    f'fogCityArmy={stats.approximate_fog_city_army} '
                    f'gatheredThisCycle={stats.approximate_army_gathered_this_cycle}'
                )

        for player in self.map.players:
            if player.index == self.map.player_index or player.index in self.map.teammates:
                continue

            playerChar = PLAYER_CHAR_BY_INDEX[player.index]
            currentEmergenceKey = f'ot_{playerChar}_current_largest_unresolved_emergence'
            if currentEmergenceKey in data:
                self.current_largest_unresolved_emergence_by_player[player.index] = UnresolvedEmergenceData.parse(self.map, data[currentEmergenceKey])

            emergenceHistoryKey = f'ot_{playerChar}_largest_unresolved_emergence_history'
            if emergenceHistoryKey in data:
                self.largest_unresolved_emergence_history_by_player[player.index] = {}
                for historicalEmergenceRaw in data[emergenceHistoryKey].split('|'):
                    if historicalEmergenceRaw == '':
                        continue

                    turnRaw, emergenceRaw = historicalEmergenceRaw.split(':', 1)
                    self.largest_unresolved_emergence_history_by_player[player.index][int(turnRaw)] = UnresolvedEmergenceData.parse(self.map, emergenceRaw)

            if f'ot_{PLAYER_CHAR_BY_INDEX[player.index]}_tcs' in data:
                fq = FogGatherQueue(player.index)
                self._gather_queues_new_by_player[player.index] = fq
                countsSplit = data[f'ot_{PLAYER_CHAR_BY_INDEX[player.index]}_tcs'].split('|')

                for sizeCountStr in countsSplit:
                    if 'x' in sizeCountStr:
                        countStr, sizeStr = sizeCountStr.strip().strip('s').split('x')
                        size = int(sizeStr)
                        num = int(countStr)

                        fq.set_amount_for_size(size, num)

        for team in self._team_indexes:
            logbook.info(
                f'OT_LOAD_POST_UPDATE_BEFORE turn={self.map.turn} team={team} '
                f'statsIsNone={self.current_team_cycle_stats[team] is None} '
                f'lastCycleEndTurn={self.get_last_cycle_end_turn()}'
            )
            self._update_cycle_stats_and_moves_no_checks(team, self.map.get_team_stats_by_team_id(team), self.get_last_cycle_end_turn(), skipTurn=True)
            logbook.info(
                f'OT_LOAD_POST_UPDATE_AFTER turn={self.map.turn} team={team} '
                f'statsIsNone={self.current_team_cycle_stats[team] is None}'
            )

        if self.map.is_army_bonus_turn:
            for team in self._team_indexes:
                self.team_score_data_history[team][self.map.turn] = self.map.get_team_stats_by_team_id(team)

        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # resume mid-late-text: restore the frozen capture banks when the dump carries
        # them; older fixtures without the key sync the scoreboard baseline to the
        # current map so the next zero transition still measures from real state.
        if 'ot_capture_state' in data:
            self._deserialize_capture_state(json.loads(data['ot_capture_state']))
        else:
            self._capture_previous_scores = self._snapshot_capture_player_scores()
            self._capture_previous_turn = self.map.turn

        self.skip_this_turn = True
        teamStatsNoneByTeam = {team: self.current_team_cycle_stats[team] is None for team in self._team_indexes}
        logbook.info(
            f'OT_LOAD_END turn={self.map.turn} '
            f'teamStatsNoneByTeam={teamStatsNoneByTeam} skipThisTurn={self.skip_this_turn}'
        )

    def calculate_cycle_stats(self, team: int, curTurnScores: TeamStats) -> CycleStatsData | None:
        # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
        # and ::test_should_account_for_annihilated_army_before_ffa_capture_transfer - while a fully dead
        # team's capture text is still pending, running the normal heuristics against the
        # zeroed scoreboard makes _validate_army_totals subtract the frozen fog pools
        # negative (the live replays drove fog army to -71/-44). Return the untouched
        # stats so the frozen bank survives until _transfer_captured_player_fog_state
        # restores and consumes it. Teams with surviving members keep normal shared-pool
        # attribution, so this only fires when the WHOLE team is at 0 score / 0 tiles.
        if curTurnScores.score == 0 and curTurnScores.tileCount == 0:
            teamPlayers = self.get_team_players(team)
            if any(playerIdx in self._unresolved_player_captures for playerIdx in teamPlayers):
                return self.current_team_cycle_stats[team]

        lastCycleEndTurn = self.get_last_cycle_end_turn()
        if lastCycleEndTurn is None:
            # Tests/test_FfaGeneralTrade.py::test_map__ffa_trade__bonus_turns_parameterized:
            # a mid-game load may lack cycle history, but transferred queues
            # still need this turn's bonuses after halving, exactly once.
            observerPlayers = {
                player for trade in self.map.general_trades
                if self.map.player_index not in (trade.player, trade.opponent)
                for player in (trade.player, trade.opponent)}
            teamPlayers = self.get_team_players(team)
            if observerPlayers.intersection(teamPlayers):
                stats = self.current_team_cycle_stats[team]
                if stats is None:
                    stats = self.initialize_cycle_stats(team)
                    self.current_team_cycle_stats[team] = stats
                stats.fog_city_count = self.calculate_team_fog_tile_data(team)[2]
                if self.map.is_city_bonus_turn:
                    self._include_city_bonus(stats)
                if self.map.is_army_bonus_turn:
                    stats.approximate_fog_city_army += stats.fog_city_count
                    for player in teamPlayers:
                        self.get_player_gather_queue(player).increment_army_bonus()
                self._check_missing_fog_gather_tiles(stats)
                self._validate_army_totals(curTurnScores, stats)
                return stats
            return None

        currentCycleStats, lastCycleScores = self._update_cycle_stats_and_moves_no_checks(team, curTurnScores, lastCycleEndTurn)

        isCycleEnd = self.map.is_army_bonus_turn
        isCityBonus = self.map.is_city_bonus_turn
        if isCityBonus:
            self._include_city_bonus(currentCycleStats)

        if isCycleEnd:
            self.team_score_data_history[team][self.map.turn] = curTurnScores
            self.team_cycle_stats_history[team][self.map.turn] = currentCycleStats
            for player in currentCycleStats.players:
                emergenceData = self.current_largest_unresolved_emergence_by_player[player]
                if emergenceData is not None:
                    self.largest_unresolved_emergence_history_by_player[player][self.map.turn] = emergenceData
                    self.current_largest_unresolved_emergence_by_player[player] = None
                history = self.largest_unresolved_emergence_history_by_player[player]
                if len(history) > UNRESOLVED_EMERGENCE_HISTORY_ROUNDS_TO_SERIALIZE:
                    for turn in sorted(history.keys(), reverse=True)[UNRESOLVED_EMERGENCE_HISTORY_ROUNDS_TO_SERIALIZE:]:
                        history.pop(turn)

            # reset certain things after recording the final cycle stuff

            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_preserve_fog_army_across_ffa_round_bonus
            # the old cycle's gather moves already earned this much net fog-city
            # army; it must survive rollover into the new cycle's pools.
            gatheredFogCityArmy = 0
            if len(currentCycleStats.players) > 0:
                gatheredFogCityArmy = max(0, self.get_fog_city_risk_in_turns_by_cycle_behavior(currentCycleStats.players[0]))

            currentCycleStats = self._start_next_cycle_stats_and_gather_queue(currentCycleStats, lastCycleStats=currentCycleStats, currentTeamStats=curTurnScores, lastCycleTeamStats=lastCycleScores)
            self.current_team_cycle_stats[currentCycleStats.team] = currentCycleStats

            for player in currentCycleStats.players:
                gatherQueue = self.get_player_gather_queue(player)
                gatherQueue.increment_army_bonus()

            self._start_team_score_next_cycle_and_record_efficiencies(curTurnScores, team, currentCycleStats)

            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_preserve_fog_army_across_ffa_round_bonus
            # move the already-gatherable fog-city army earned by the old cycle's
            # gather moves out of the city pool and into both available fog-army
            # pools, conserving the raw+city total exactly.
            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_discount_inferred_city_gathering_across_round_bonus:
            # city gathering suffers the same opponent-specific retraversal/materialization
            # slippage as land gathering. Discount the carry before transferring it so the
            # unmobilized portion remains in the city pool instead of inflating immediately
            # available fog army for the entire next round.
            if gatheredFogCityArmy > 0:
                latestAttackData = self.team_attack_cycle_timings[team][-1]
                observedEfficiency = min(latestAttackData.expected_efficiency, latestAttackData.expected_true_efficiency)
                # A one-city opponent can usually interleave that city's gather with normal
                # expansion. Management slippage ramps in as simultaneous fog cities compete
                # for the same move budget; at five or more cities the observed move-efficiency
                # discount applies fully.
                cityCount = max(1, currentCycleStats.fog_city_count)
                managementScale = min(1.0, (cityCount - 1) / max(1, FOG_CITY_COUNT_FOR_FULL_MANAGEMENT_SLIPPAGE - 1))
                cityCarryEfficiency = 1.0 - (1.0 - observedEfficiency) * managementScale
                gatheredFogCityArmy = int(gatheredFogCityArmy * cityCarryEfficiency + 0.5)
            if gatheredFogCityArmy > 0:
                currentCycleStats.approximate_fog_city_army -= gatheredFogCityArmy
                currentCycleStats.approximate_fog_army_available_total += gatheredFogCityArmy
                currentCycleStats.approximate_fog_army_available_total_true += gatheredFogCityArmy
                logbook.info(f'OT_FOG_CITY_CARRY turn={self.map.turn} team={team} amount={gatheredFogCityArmy}')

        # Tests: Tests/test_GeneralTrade.py - exact trade reseed runs AFTER the
        # bonus/rollover accounting above but BEFORE missing-tile checks and
        # score-conservation validation so the reseeded values are what gets
        # validated. Idempotent (queue contents are fully replaced).
        self._reseed_general_trade_fog_state(currentCycleStats)

        self._check_missing_fog_gather_tiles(currentCycleStats)

        self._validate_army_totals(curTurnScores, currentCycleStats)

        return currentCycleStats

    def _get_traded_players_for_team(self, currentCycleStats: CycleStatsData) -> typing.Set[int]:
        """Returns the subset of this team's players involved in ANY detected
        general trade this turn - their emergences/moves/fog losses are swap
        artifacts and must be skipped, for observed trades too."""
        traded = self.map.traded_players_this_turn
        if not traded:
            return set()
        return {pIdx for pIdx in currentCycleStats.players if pIdx in traded}

    def _get_exact_reseed_players_for_team(self, currentCycleStats: CycleStatsData) -> typing.Set[int]:
        """Returns the subset of this team's players whose queues/fog pools
        can be rebuilt with EXACT knowledge this turn - only trades we
        participated in, where every transferred tile's state is known."""
        selfTraded = {
            pIdx for t in self.map.general_trades
            for pIdx in (t.player, t.opponent)
            if t.player == self.map.player_index or t.opponent == self.map.player_index}
        if not selfTraded:
            return set()
        return {pIdx for pIdx in currentCycleStats.players if pIdx in selfTraded}

    def _reseed_general_trade_fog_state(self, currentCycleStats: CycleStatsData) -> None:
        """
        Rebuilds the gather queue + fog pools of every traded player on this
        team from the exact post-trade map state (the trade gives perfect
        information about what was exchanged): the queue holds EVERY current
        fog non-city non-general enemy land tile at its exact army value,
        replacing stale contents entirely; the fog-city pool holds the FULL
        raw armies of hidden enemy cities+generals; no army is auto-gathered
        (available fog army total is 0).
        """
        tradedPlayers = self._get_exact_reseed_players_for_team(currentCycleStats)
        if len(tradedPlayers) == 0:
            return

        # partner lookup across every self-involving trade this turn
        partnerByPlayer: typing.Dict[int, int] = {}
        for t in self.map.general_trades:
            if t.player == self.map.player_index or t.opponent == self.map.player_index:
                partnerByPlayer[t.player] = t.opponent
                partnerByPlayer[t.opponent] = t.player
        fogCityArmy = 0
        fogCityCount = 0
        for pIdx in tradedPlayers:
            # in an atomic swap EVERY tile the traded player owns arrived from
            # the other player's land - a tile marked as theirs that did not
            # flip this turn is stale predicted-fog memory, not real ownership
            otherTraded = partnerByPlayer.get(pIdx, pIdx)
            queue = self.get_player_gather_queue(pIdx)
            for size, count in queue.get_amount_dict().items():
                queue.set_amount_for_size(size, 0)

            for tile in self.map.get_all_tiles():
                if tile.player != pIdx or tile.visible or tile.isMountain:
                    continue
                if tile.delta.oldOwner != otherTraded and tile is not self.map.generals[pIdx]:
                    continue
                if tile.isCity or tile.isGeneral:
                    fogCityArmy += tile.army
                    fogCityCount += 1
                else:
                    queue.append(tile.army)

            # stale unresolved-emergence records for the swapped identity no
            # longer describe real army timing after the land transfer
            self.current_largest_unresolved_emergence_by_player[pIdx] = None

        # Tests: Tests/test_GeneralTrade.py - the pools are TEAM-shared, so
        # when the team has unaffected members with unknown fog land we keep
        # their existing contribution conservatively instead of zeroing it;
        # exact zero only applies when every fog tile in the team belongs to
        # the traded pair (or unaffected members are fully visible).
        unaffected = [pIdx for pIdx in currentCycleStats.players if pIdx not in tradedPlayers]
        # scoreboard-based fog check: an unaffected teammate with fog tiles we
        # never saw has no remembered tiles at all, so remembered-tile scans
        # would falsely claim them fully visible
        allUnaffectedFullyVisible = all(
            self.calculate_player_fog_tile_data(pIdx)[0] == 0
            for pIdx in unaffected)
        if len(unaffected) == 0 or allUnaffectedFullyVisible:
            currentCycleStats.approximate_fog_city_army = fogCityArmy
            currentCycleStats.fog_city_count = fogCityCount
            currentCycleStats.approximate_fog_army_available_total = 0
            currentCycleStats.approximate_fog_army_available_total_true = 0
        else:
            currentCycleStats.fog_city_count = max(currentCycleStats.fog_city_count, fogCityCount)
            currentCycleStats.approximate_fog_city_army = max(currentCycleStats.approximate_fog_city_army, fogCityArmy)

    def _update_cycle_stats_and_moves_no_checks(self, team: int, curTurnScores: TeamStats, lastCycleEndTurn: int, skipTurn: bool = False):
        lastTurnScores = self.current_team_scores[team]
        currentCycleStats = self.current_team_cycle_stats[team]
        if currentCycleStats is None:
            currentCycleStats = self.initialize_cycle_stats(team)

        lastCycleScores = self.team_score_data_history[team].get(lastCycleEndTurn, None)
        # lastCycleStats = self.team_cycle_stats_history[team].get(lastCycleEndTurn, None)

        # Tests: Tests/test_GeneralTrade.py - on a general-trade turn the bulk
        # land swap must not be classified as heuristic reveals/emergences/
        # moves/vision losses for the two exchanged player identities; their
        # fog model is rebuilt exactly in _reseed_general_trade_fog_state
        # instead (called after bonus/rollover accounting in
        # calculate_cycle_stats). Unrelated teams still get normal handling.
        tradedThisTurn = self._get_traded_players_for_team(currentCycleStats)

        if not skipTurn and not tradedThisTurn:
            self._handle_reveals(currentCycleStats)
            self._handle_emergences(currentCycleStats)
            self._handle_moves_into_fog(currentCycleStats)
            self._update_team_cycle_stats_based_on_turn_deltas(currentCycleStats, currentTeamStats=curTurnScores, lastTurnTeamStats=lastTurnScores)
            self._handle_vision_losses(currentCycleStats)

        currentCycleStats.fog_city_count = curTurnScores.cityCount
        for pIdx in currentCycleStats.players:
            p = self.map.players[pIdx]
            if p.tileCount == 0:
                continue
            for c in p.cities:
                if c.visible:
                    logbook.info(f"Player {pIdx} city {c} is visible, reducing fog city count from {currentCycleStats.fog_city_count} to {currentCycleStats.fog_city_count - 1}")
                    currentCycleStats.fog_city_count -= 1
            if p.general is not None and p.general.isGeneral and p.general.visible:
                logbook.info(f"Player {pIdx} general {p.general} is visible, reducing fog city count from {currentCycleStats.fog_city_count} to {currentCycleStats.fog_city_count - 1}")
                currentCycleStats.fog_city_count -= 1

        self._update_team_cycle_stats_relative_to_last_cycle(currentCycleStats, currentTeamStats=curTurnScores, lastCycleScores=lastCycleScores)

        return currentCycleStats, lastCycleScores

    def _update_team_cycle_stats_based_on_turn_deltas(self, currentCycleStats: CycleStatsData, currentTeamStats: TeamStats, lastTurnTeamStats: TeamStats):
        unexplainedTileDelta = 0

        for playerIdx in currentCycleStats.players:
            player = self.map.players[playerIdx]
            if player.dead:
                continue

            unexplainedTileDelta += player.unexplainedTileDelta

            if player.last_move is None:
                self._check_missing_move(player, currentCycleStats, currentTeamStats=currentTeamStats)
            else:
                self._check_visible_move(player, currentCycleStats)

    def initialize_cycle_stats(self, team: int) -> CycleStatsData:
        players = self.get_team_players(team)
        stats = CycleStatsData(team, players)
        return stats

    def get_team_players(self, team: int) -> typing.List[int]:
        if team == -1:
            return [-1]
        return self._players_lookup_by_team[team]

    def get_team_players_by_player(self, player: int) -> typing.List[int]:
        if player == -1:
            return [-1]
        return self._players_lookup_by_team[self._team_lookup_by_player[player]]

    def did_player_make_fog_capture_move(self, player: int) -> bool:
        return self.last_player_move_type[player] == PlayerMoveCategory.FogCapture

    def did_player_make_fog_gather_move(self, player: int) -> bool:
        return self.last_player_move_type[player] == PlayerMoveCategory.FogGather

    def _check_missing_move(self, player: Player, currentCycleStats: CycleStatsData, currentTeamStats: TeamStats):
        # if player.unexplainedTileDelta > 5:
        #     # they captured someone, ignore...?
        #     return
        #
        # elif player.unexplainedTileDelta > 0:
        knownDelta = player.knownScoreDelta
        playerAnnihilated = knownDelta - player.actualScoreDelta

        hasPerfectPlayerInfo = self.map.remainingPlayers == 2 or self.map.is_2v2
        isPotentialMultiPartFogCap = player.tileCount > 0 and ((player.standingArmy > 30 and playerAnnihilated > player.standingArmy // player.tileCount) or (playerAnnihilated > 1 and hasPerfectPlayerInfo))

        predeterminedLastMove = self.last_player_move_type[player.index]
        if predeterminedLastMove != PlayerMoveCategory.FogGather:
            logbook.info(f'We know p{player.index} move was {predeterminedLastMove}. Doing nothing? Annihilated {playerAnnihilated}.')
            return
            # if predeterminedLastMove == PlayerMoveCategory.FogCapture:
            #     logbook.info(f'We know p{player.index} move was {predeterminedLastMove}. Doing nothing? Annihilated {playerAnnihilated}.')
            #     return

        if player.unexplainedTileDelta > 0 and currentTeamStats.unexplainedTileDelta >= 0:
            teamAnnihilatedFog = self._get_team_annihilated_fog_internal(currentTeamStats, player)

            if teamAnnihilatedFog > 0:
                tookCity = player.lastCityCount < player.cityCount
                reason = 'attacked another player'
                if tookCity:
                    reason = 'captured city'
                    if currentCycleStats.team != self.map.team_ids_by_player_index[self.map.player_index]:
                        currentCycleStats.neutral_city_army_spent += teamAnnihilatedFog
                        gatherMoveCount = currentCycleStats.moves_spent_gathering_fog_tiles + currentCycleStats.moves_spent_gathering_visible_tiles
                        self.record_neutral_city_capture_gather_time(
                            player.index,
                            teamAnnihilatedFog,
                            gatherMoveCount,
                            currentCycleStats.approximate_army_gathered_this_cycle)

                logbook.info(f'Assuming p{player.index} {reason} under fog, annihilated {playerAnnihilated}.')
                # player is fighting a player in the fog and capped their tile (or attacked neutral non-zero tiles)
                self._assume_fog_player_capture_move(player, currentCycleStats, teamAnnihilatedFog)
                teamAnnihilatedFog = 0
            elif teamAnnihilatedFog < 0:
                logbook.error(f'This should be impossible unless we mis-counted cities... p{player.index} captured ally tile under fog (or ffa player capture?), annihilated {playerAnnihilated}.')
                # they must have captured someone or taken an allied tile
                self._assume_fog_gather_move(player, currentCycleStats, gatheringAllyTile=True)
            else:
                logbook.info(f'Assuming p{player.index} captured neutral tile in fog, annihilated {playerAnnihilated}.')
                # must be neutral capture
                self._assume_fog_empty_tile_capture_move(player, currentCycleStats)
            #
            # if teamAnnihilatedFog != 0 and self.map.is_player_on_team_with(player.fighting_with_player, player.index):
            #     # then captured a neutral tile, otherwise captured the delta worth of other player fight delta
        elif player.unexplainedTileDelta < 0:
            if currentTeamStats.unexplainedTileDelta < 0:
                logbook.info(f'Assuming p{player.index} was under attack under the fog, annihilated {playerAnnihilated}.')
                self._assume_fog_under_attack_move(player, currentCycleStats, tileCapturedBySomeoneElse=True, annihilated=playerAnnihilated)
            else:
                # ally took one of their tiles, and they gathered, so this is also just a fog gather move
                logbook.info(f'Assuming p{player.index} had a tile captured by their ally, fog gather move.')
                self._assume_fog_gather_move(player, currentCycleStats, gatheringAllyTile=False)
        elif isPotentialMultiPartFogCap:
            # player capping neutral city, or something? or being attacked for non-lethal tile damage? Probably no-op here, but lets assume gather move for now.
            logbook.info(f'Assuming p{player.index} half-capture despite no tile change because army annihilation of {playerAnnihilated}.')
            self._assume_fog_player_capture_move(player, currentCycleStats, annihilatedFogArmy=playerAnnihilated, noCapture=True)
        elif playerAnnihilated > 0:
            # player capping neutral city, or something? or being attacked for non-lethal tile damage? Probably no-op here, but lets assume gather move for now.
            logbook.info(f'Assuming p{player.index} gathermove because no tile change DESPITE army annihilation of {playerAnnihilated}.')
            self._assume_fog_gather_move(player, currentCycleStats, gatheringAllyTile=False)

            self.consume_fog_army_no_move(player.index, playerAnnihilated, allowConsumeGatherTile=True, currentCycleStats=currentCycleStats)
        else:
            logbook.info(f'Assuming p{player.index} gathermove based on no detected changes. playerAnnihilated {playerAnnihilated}')
            self._assume_fog_gather_move(player, currentCycleStats, gatheringAllyTile=False)

    def _check_visible_move(self, player: Player, currentCycleStats: CycleStatsData):
        source: Tile
        dest: Tile
        source, dest, movedHalf = player.last_move
        if self.map.is_player_on_team_with(player.index, dest.delta.oldOwner):
            if dest.visible:
                if dest.delta.oldArmy > 1 or not dest.delta.gainedSight:
                    currentCycleStats.moves_spent_gathering_visible_tiles += 1
                    self.last_player_move_type[player.index] = PlayerMoveCategory.VisibleGather
                else:
                    self.last_player_move_type[player.index] = PlayerMoveCategory.Wasted
            else:
                currentCycleStats.moves_spent_gathering_fog_tiles += 1
                self.last_player_move_type[player.index] = PlayerMoveCategory.FogGather
        else:
            currentCycleStats.moves_spent_capturing_visible_tiles += 1
            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
            # visible combat annihilation must credit BOTH teams' cycle stats: when our
            # stack kills the enemy's emerged attack (or vice versa), the defender's team
            # needs the annihilated total so did_player_already_attack_this_round keeps
            # seeing the spent attack army after visible_army_large drops to zero.
            annihilated = -source.delta.armyDelta
            if dest.player == player.index:
                annihilated -= dest.army - dest.delta.expectedDelta
            currentCycleStats.army_annihilated_visible += annihilated
            if dest.delta.oldOwner >= 0 and not self.map.is_player_on_team_with(player.index, dest.delta.oldOwner):
                defenderTeam = self._team_lookup_by_player[dest.delta.oldOwner]
                defenderStats = self.current_team_cycle_stats[defenderTeam]
                if defenderStats is not None:
                    defenderStats.army_annihilated_visible += max(0, annihilated)

            if dest.delta.oldOwner == -1 and dest.isCity:
                currentCycleStats.neutral_city_army_spent += dest.delta.oldArmy
                gatherMoveCount = currentCycleStats.moves_spent_gathering_fog_tiles + currentCycleStats.moves_spent_gathering_visible_tiles
                self.record_neutral_city_capture_gather_time(
                    player.index,
                    dest.delta.oldArmy,
                    gatherMoveCount,
                    currentCycleStats.approximate_army_gathered_this_cycle)

            self.last_player_move_type[player.index] = PlayerMoveCategory.VisibleCapture

    def _assume_fog_gather_move(self, player: Player, currentCycleStats: CycleStatsData, gatheringAllyTile: bool):
        playerToGatherFromQueue = player.index
        if gatheringAllyTile:
            for pIdx in currentCycleStats.players:
                if pIdx == player.index:
                    continue
                playerToGatherFromQueue = pIdx

        gatherQueueSource = self.get_player_gather_queue(playerToGatherFromQueue)
        # UnitTests/test_OpponentTracker.py::OpponentTrackerAccountingUnitTests.test_should_model_retraversal_moves_as_low_value_fog_gathers:
        # some inferred friendly-fog moves are an existing stack retraversing its own 2s/3s,
        # not a perfect first-time gather of the largest hidden tile. Model a deterministic
        # high-value/low-value cadence; otherwise every repeated move manufactures
        # maximum mobile fog army while the large tiles that were actually left behind vanish
        # from the queue.
        isLowValueRetraceMove = currentCycleStats.moves_spent_gathering_fog_tiles % FOG_GATHER_RETRACE_CYCLE_LENGTH == FOG_GATHER_HIGH_VALUE_MOVES_PER_RETRACE_CYCLE
        if isLowValueRetraceMove and gatherQueueSource.cur_max_tile_size > 2:
            gatherVal = gatherQueueSource.remove_queued_gather_closest_to_amount(2, leaveOne=False)
        else:
            gatherVal = gatherQueueSource.pop_next_highest(leaveOne=False)
        if gatherVal and gatherVal > 0:
            gatherQueueDest = self.get_player_gather_queue(player.index)
            gatherQueueDest.append(1)

            currentCycleStats.approximate_army_gathered_this_cycle += gatherVal - 1
            currentCycleStats.approximate_fog_army_available_total += gatherVal - 1
            currentCycleStats.approximate_fog_army_available_total_true += gatherVal - 1
            logbook.info(f'increasing p{player.index}s gather value by {gatherVal}')
        else:
            logbook.info(f'No gather value to dequeue for p{player.index} ')
            # then assume launch from city!?
            # if currentCycleStats.approximate_fog_city_army > 0:
            #     currentCycleStats.approximate_fog_army_available_total += self.pull_one_fog_city_army(player.index)
            #     currentCycleStats.approximate_fog_army_available_total_true += self.pull_one_fog_city_army(player.index)

        currentCycleStats.moves_spent_gathering_fog_tiles += 1
        self.last_player_move_type[player.index] = PlayerMoveCategory.FogGather

    def _assume_fog_empty_tile_capture_move(self, player: Player, currentCycleStats: CycleStatsData):
        """Apply a zero-value neutral tile capture (so, no army was annihilated). Prefers using 2's to capture empty tiles before using gathered army."""
        gatherQueue = self.get_player_gather_queue(player.index)

        if not self._try_remove_queued_gather_for_amount(player.index, 2, leaveOne=True):
            currentCycleStats.approximate_army_gathered_this_cycle -= 1
            currentCycleStats.approximate_fog_army_available_total -= 1
            currentCycleStats.approximate_fog_army_available_total_true -= 1
            currentCycleStats.number_assumed_two_expansions_that_may_be_fog_distance += 1

        self._check_available_fog_army(currentCycleStats, forceFullArmyUsageFirst=True)

        currentCycleStats.moves_spent_capturing_fog_tiles += 1
        currentCycleStats.tiles_gained += 1
        gatherQueue.append(1)

        self.last_player_move_type[player.index] = PlayerMoveCategory.FogCapture

    def _assume_fog_player_capture_move(self, player: Player, currentCycleStats: CycleStatsData, annihilatedFogArmy: int, noCapture: bool = False):
        currentCycleStats.army_annihilated_fog += annihilatedFogArmy
        currentCycleStats.approximate_army_gathered_this_cycle -= annihilatedFogArmy
        currentCycleStats.approximate_fog_army_available_total -= annihilatedFogArmy
        currentCycleStats.approximate_fog_army_available_total_true -= annihilatedFogArmy
        gatherQueue = self.get_player_gather_queue(player.index)

        # if the annihilated army overdraws us, but they have a gatherable tile greater than the overdrawn amount, use that tile to perform the capture instead of using our gathered fog army.
        if currentCycleStats.approximate_fog_army_available_total < 0 and gatherQueue.peek_next_highest() > annihilatedFogArmy + 2:  # +2 because to capture they should have 1 tile left on source and 1 tile on dest. Usually they wont be colliding non-capture in the fog.
            self._remove_queued_gather_closest_to_amount(player.index, annihilatedFogArmy + 2, leaveOne=True)
            currentCycleStats.approximate_army_gathered_this_cycle += annihilatedFogArmy
            currentCycleStats.approximate_fog_army_available_total += annihilatedFogArmy
            currentCycleStats.approximate_fog_army_available_total_true += annihilatedFogArmy

        self._check_available_fog_army(currentCycleStats, forceFullArmyUsageFirst=True)

        currentCycleStats.moves_spent_capturing_fog_tiles += 1

        if not noCapture:
            currentCycleStats.approximate_army_gathered_this_cycle -= 1
            currentCycleStats.approximate_fog_army_available_total -= 1
            currentCycleStats.approximate_fog_army_available_total_true -= 1
            currentCycleStats.tiles_gained += 1
            gatherQueue.append(1)

        self.last_player_move_type[player.index] = PlayerMoveCategory.FogCapture

    def _assume_fog_under_attack_move(self, player: Player, currentCycleStats: CycleStatsData, tileCapturedBySomeoneElse: bool, annihilated: int):
        if tileCapturedBySomeoneElse:
            currentCycleStats.tiles_gained -= 1
        else:
            self._assume_fog_gather_move(player, currentCycleStats, gatheringAllyTile=False)
        # if player.fighting_with_player != -1:

        if annihilated <= self.assumed_player_average_tile_values[player.index] * 1.5:
            # then we assume they didnt use gathered army to block the attack and weren't just having land taken.
            removed = self._remove_queued_gather_closest_to_amount(player.index, annihilated, leaveOne=False)
            if removed != -1:
                annihilated -= removed

        currentCycleStats.approximate_fog_army_available_total -= annihilated
        currentCycleStats.approximate_fog_army_available_total_true -= annihilated
        currentCycleStats.approximate_army_gathered_this_cycle -= annihilated

    def recalculate_average_tile_values(self):
        for team in self._team_indexes:
            curCycleStats = self.current_team_cycle_stats[team]
            curTeamStats = self.current_team_scores[team]
            lastCycleStats = self.get_last_cycle_stats_by_team(team)

            if curCycleStats is None:
                continue

            teamHasGatheredAllTiles = curCycleStats.approximate_army_gathered_this_cycle >= curTeamStats.standingArmy - curCycleStats.approximate_fog_city_army

            teamAverageUngatheredTileVal = self._calculate_tile_average_value(curCycleStats, curTeamStats, lastCycleStats)

            for playerIndex in self._players_lookup_by_team[team]:
                player = self.map.players[playerIndex]
                if player.dead:
                    self.assumed_player_average_tile_values[player.index] = 0.0
                    continue

                if teamHasGatheredAllTiles:
                    logbook.info(f"PLAYER GATHERED ALL TILES? CALCED {teamAverageUngatheredTileVal} VS OUR EXPECTED 1.0")
                    teamAverageUngatheredTileVal = 1.0

                self.assumed_player_average_tile_values[player.index] = teamAverageUngatheredTileVal

    def _calculate_tile_average_value(self, curCycleStats: CycleStatsData, curTeamStats: TeamStats, lastCycleStats: CycleStatsData | None) -> float:
        """
        What is probably the average value of the tiles this player has besides cities and stuff.

        @param curCycleStats:
        @param curTeamStats:
        @return:
        """

        fogTileCount, fogArmyAmount, fogCityCount, playerCount = self.calculate_team_fog_tile_data(curCycleStats.team)

        # if (self.map.turn - 1) % 50 == 0:
        #     # 2s count = last cycle gathered turns + lastCycle fog captures, everything else we assume keeps growing
        #     num2s = 0
        #     if lastCycleStats is not None:
        #         num2s += lastCycleStats.moves_spent_gathering_fog_tiles
        #         num2s += lastCycleStats.moves_spent_capturing_fog_tiles
        #     curCycleStats.approximate_number_of_2s = num2s

        relevantFogArmy = fogArmyAmount - curCycleStats.approximate_army_gathered_this_cycle - curCycleStats.approximate_fog_city_army

        ungatheredTileCount = fogTileCount - curCycleStats.moves_spent_gathering_fog_tiles - fogCityCount
        #
        # tileDistribution = [2] * min(ungatheredTileCount, curCycleStats.approximate_number_of_2s)
        #
        # movesExpectedToGather = 25 * playerCount

        average = 0.0
        if ungatheredTileCount > 0:
            average = relevantFogArmy / ungatheredTileCount

        return average

    def get_last_cycle_stats_by_team(self, team: int, cyclesToGoBack: int = 0) -> CycleStatsData | None:
        lastCycleTurn = self.get_last_cycle_end_turn(cyclesToGoBack=cyclesToGoBack)
        return self.team_cycle_stats_history[team].get(lastCycleTurn, None)

    def get_last_cycle_stats_by_player(self, player: int, cyclesToGoBack: int = 0) -> CycleStatsData | None:
        return self.get_last_cycle_stats_by_team(self._team_lookup_by_player[player], cyclesToGoBack=cyclesToGoBack)

    def get_last_cycle_score_by_team(self, team: int, cyclesToGoBack: int = 0) -> TeamStats | None:
        lastCycleTurn = self.get_last_cycle_end_turn(cyclesToGoBack=cyclesToGoBack)
        return self.team_score_data_history[team].get(lastCycleTurn, None)

    def get_last_cycle_score_by_player(self, player: int, cyclesToGoBack: int = 0) -> TeamStats | None:
        return self.get_last_cycle_score_by_team(self._team_lookup_by_player[player], cyclesToGoBack=cyclesToGoBack)

    def get_player_gather_queue(self, player: int) -> FogGatherQueue:
        if player == -1:
            raise AssertionError(f'Player p{player} is not a valid player to retrieve a gather queue for')
        return self._gather_queues_new_by_player[player]

    def handle_general_trade(self, trade: GeneralTrade) -> None:
        """
        For an OBSERVED (non-self) general trade, each traded player's fog
        gather queue receives the OTHER player's halved contents: an
        observer cannot see the swapped land itself, so the pair's seeded
        estimates exchange at ceil(amount/2). Self-involved trades use the
        exact reseed in _reseed_general_trade_fog_state instead.
        Tests: Tests/test_FfaGeneralTrade.py test_map__ffa_trade__territory_and_queue_swap.
        """
        if trade.player == self.map.player_index or trade.opponent == self.map.player_index:
            return
        pA, pB = trade.player, trade.opponent
        qA = self.get_player_gather_queue(pA)
        qB = self.get_player_gather_queue(pB)
        histA = dict(qA.get_amount_dict())
        histB = dict(qB.get_amount_dict())
        # Tests: Tests/test_FfaGeneralTrade.py - halving can COLLIDE (ceil(1/2)
        # == ceil(2/2) == 1): aggregate the halved counts BEFORE rebuilding or
        # the last-written bin silently drops the collided entries.
        halvedA: typing.Dict[int, int] = {}
        for amt, cnt in histA.items():
            half = (amt + 1) // 2
            halvedA[half] = halvedA.get(half, 0) + cnt
        halvedB: typing.Dict[int, int] = {}
        for amt, cnt in histB.items():
            half = (amt + 1) // 2
            halvedB[half] = halvedB.get(half, 0) + cnt
        # clear then rebuild each queue from the other's halved histogram
        for amt in list(histA.keys()):
            qA.set_amount_for_size(amt, 0)
        for amt in list(histB.keys()):
            qB.set_amount_for_size(amt, 0)
        for amt, cnt in halvedB.items():
            qA.set_amount_for_size(amt, cnt)
        for amt, cnt in halvedA.items():
            qB.set_amount_for_size(amt, cnt)

        # Tests: Tests/test_FfaGeneralTrade.py - unresolved-emergence SPATIAL
        # records (current + history) belong to the territory that just
        # swapped: exchange them between the pair with amounts halved the same
        # way the land halved. Behavioral history/counters stay with the real
        # player.
        curA = self.current_largest_unresolved_emergence_by_player[pA]
        curB = self.current_largest_unresolved_emergence_by_player[pB]
        self.current_largest_unresolved_emergence_by_player[pA] = (
            UnresolvedEmergenceData((curB.amount + 1) // 2, curB.tile) if curB is not None else None)
        self.current_largest_unresolved_emergence_by_player[pB] = (
            UnresolvedEmergenceData((curA.amount + 1) // 2, curA.tile) if curA is not None else None)
        histEmergA = self.largest_unresolved_emergence_history_by_player[pA]
        histEmergB = self.largest_unresolved_emergence_history_by_player[pB]
        self.largest_unresolved_emergence_history_by_player[pA] = {
            turn: UnresolvedEmergenceData((e.amount + 1) // 2, e.tile)
            for turn, e in histEmergB.items()}
        self.largest_unresolved_emergence_history_by_player[pB] = {
            turn: UnresolvedEmergenceData((e.amount + 1) // 2, e.tile)
            for turn, e in histEmergA.items()}

        # assumed average tile values describe the territory that swapped -
        # halved like the transferred armies (float estimate)
        avgA = self.assumed_player_average_tile_values[pA]
        avgB = self.assumed_player_average_tile_values[pB]
        self.assumed_player_average_tile_values[pA] = avgB / 2.0
        self.assumed_player_average_tile_values[pB] = avgA / 2.0

        # singleton FFA teams: the LIVE fog pools are territorial estimates -
        # they swap AND halve with the land (the transferred armies arrive at
        # ceil(raw/2)); sign-preserving ceil keeps legitimate negative
        # accounting; fog_city_COUNT swaps unchanged (cities don't halve).
        # Mixed-team pools are shared and can't be split, so only singleton
        # memberships get exact per-player swaps.
        teamA = self._team_lookup_by_player[pA]
        teamB = self._team_lookup_by_player[pB]
        statsA = self.current_team_cycle_stats[teamA]
        statsB = self.current_team_cycle_stats[teamB]
        if (statsA is not None and statsB is not None
                and len(statsA.players) == 1 and len(statsB.players) == 1):
            availA = statsA._approximate_fog_army_available_total
            availB = statsB._approximate_fog_army_available_total
            trueA = statsA._approximate_fog_army_available_total_true
            trueB = statsB._approximate_fog_army_available_total_true
            cityArmyA = statsA.approximate_fog_city_army
            cityArmyB = statsB.approximate_fog_city_army
            statsA._approximate_fog_army_available_total = (availB + 1) // 2
            statsB._approximate_fog_army_available_total = (availA + 1) // 2
            statsA._approximate_fog_army_available_total_true = (trueB + 1) // 2
            statsB._approximate_fog_army_available_total_true = (trueA + 1) // 2
            statsA.approximate_fog_city_army = (cityArmyB + 1) // 2
            statsB.approximate_fog_city_army = (cityArmyA + 1) // 2
            statsA.fog_city_count, statsB.fog_city_count = (
                statsB.fog_city_count, statsA.fog_city_count)

    def _update_team_cycle_stats_relative_to_last_cycle(
        self,
        currentCycleStats,
        currentTeamStats,
        lastCycleScores
    ):
        # in theory this should be kept up to date
        calculatedTilesGained = currentTeamStats.tileCount - lastCycleScores.tileCount
        if calculatedTilesGained != currentCycleStats.tiles_gained:
            logbook.info(f'team[{currentCycleStats.team}]: calculatedTilesGained {calculatedTilesGained} != currentCycleStats.tiles_gained {currentCycleStats.tiles_gained}, updating...')
            currentCycleStats.tiles_gained = calculatedTilesGained

        currentCycleStats.score_gained = currentTeamStats.score - lastCycleScores.score
        currentCycleStats.cities_gained = currentTeamStats.cityCount - lastCycleScores.cityCount

        # currentCycleStats.moves_spent_capturing_fog_tiles = currentCycleStats.moves_spent_capturing_fog_tiles
        # currentCycleStats.moves_spent_capturing_visible_tiles = currentCycleStats.moves_spent_capturing_visible_tiles
        # currentCycleStats.moves_spent_gathering_fog_tiles = currentCycleStats.moves_spent_gathering_fog_tiles
        # currentCycleStats.moves_spent_gathering_visible_tiles = currentCycleStats.moves_spent_gathering_visible_tiles

        # currentCycleStats.approximate_army_gathered_this_cycle = currentCycleStats.approximate_army_gathered_this_cycle
        # currentCycleStats.army_annihilated_visible = currentCycleStats.army_annihilated_visible
        # currentCycleStats.army_annihilated_fog = currentCycleStats.army_annihilated_fog
        # currentCycleStats.army_annihilated_total = currentCycleStats.army_annihilated_total
        # currentCycleStats.approximate_fog_army_available_total = currentCycleStats.approximate_fog_army_available_total
        # currentCycleStats.approximate_fog_army_available_total_true = currentCycleStats.approximate_fog_army_available_total_true
        # currentCycleStats.approximate_fog_city_army = currentCycleStats.approximate_fog_city_army

    def _start_next_cycle_stats_and_gather_queue(
            self,
            currentCycleStats: CycleStatsData,
            lastCycleStats: CycleStatsData,
            currentTeamStats: TeamStats,
            lastCycleTeamStats: TeamStats
    ):
        nextStats = CycleStatsData(currentCycleStats.team, currentCycleStats.players)

        nextStats.approximate_fog_army_available_total = currentCycleStats.approximate_fog_army_available_total
        nextStats.approximate_fog_army_available_total_true = currentCycleStats.approximate_fog_army_available_total_true
        nextStats.approximate_fog_city_army = currentCycleStats.approximate_fog_city_army
        nextStats.fog_city_count = currentCycleStats.fog_city_count
        fogTileCount, fogArmyAmount, fogCityCount, playerCountAliveOnTeam = self.calculate_team_fog_tile_data(currentCycleStats.team)
        # fog cities also get army bonus, and this is cycle bonus turn.
        nextStats.approximate_fog_city_army += fogCityCount

        return nextStats

    def _handle_emergences(self, currentCycleStats: CycleStatsData):
        toKeep = {}
        for tile, emergingPlayer, emergence in self._emergences:
            key = (tile, emergingPlayer)
            exist = toKeep.get(key, None)
            if exist is not None:
                _, __, existEmergence = exist
                if emergence <= existEmergence:
                    continue

            toKeep[key] = (tile, emergingPlayer, emergence)
        #
        # sumByPlayer = [0 for _ in self.map.players]
        # for tile, emergingPlayer, emergence in toKeep.values():
        #     sumByPlayer[emergingPlayer] += emergence

        for tile, emergingPlayer, emergence in sorted(toKeep.values(), key=lambda tup: tup[2]):
            logbook.info(f'oppTracker _handle_emergences: {tile} for p{emergingPlayer}, amount {emergence}')

            if emergence < 0:
                emergence = abs(emergence)  # -1

            if emergingPlayer in currentCycleStats.players:
                self._execute_emergence(currentCycleStats, tile, emergence, emergingPlayer)

    def _handle_moves_into_fog(self, currentCycleStats: CycleStatsData):
        used = set()
        for army in self._moves_into_fog:
            if army.player not in currentCycleStats.players:
                continue

            if army.name in used:
                continue

            if army.last_seen_turn < self.map.turn - 1:
                continue

            stats = self.get_current_cycle_stats_by_player(army.player)
            stats.approximate_fog_army_available_total += army.value
            stats.approximate_fog_army_available_total_true += army.value
            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_shouldnt_leave_fog_army_behind_on_entangled_emergence:
            # the tracked army entering fog is already the move. Do not also treat that same
            # turn as an unobserved perfect gather and manufacture another tile's worth of fog army.
            self.last_player_move_type[army.player] = PlayerMoveCategory.FogRetraversal
            used.add(army.name)

    def _infer_and_remove_revealed_ungathered_amount(self, player: int, armyToUse: int) -> int:
        """
        Infer the ungathered queue component of a newly revealed enemy tile and remove it.

        If the queue contains a tile of exactly the revealed size, the revealed tile may have
        been completely ungathered. Otherwise the largest queued tile is the best available
        estimate for the unmoved tile that the revealed army was sitting on. The returned
        amount is capped at armyToUse even when the removed queue entry was larger.

        @param player: Player whose gather queue should be updated.
        @param armyToUse: Revealed raw army amount to reconcile.
        @return: The portion of armyToUse attributed to the ungathered queue.
        """
        gatherQueue = self.get_player_gather_queue(player)
        if gatherQueue.length == 0 or armyToUse <= 0:
            return 0

        if gatherQueue.get_count(armyToUse) > 0:
            if gatherQueue.try_remove_queued_gather_for_exact_amount(armyToUse, leaveOne=False):
                return armyToUse

        largestQueuedTile = gatherQueue.peek_next_highest()
        if largestQueuedTile <= 0:
            return 0

        removedAmount = gatherQueue.pop_next_highest(leaveOne=False)
        return min(removedAmount, armyToUse)

    def _handle_reveals(self, currentCycleStats: CycleStatsData):
        for tile in self._revealed:
            if tile.player not in currentCycleStats.players:
                continue

            fogTileCount, fogArmyAmount, fogCityCount = self.calculate_player_fog_tile_data(tile.player)

            delta = abs(tile.delta.unexplainedDelta)
            armyToUse = max(delta, tile.army)

            if tile.delta.gainedSight and tile.army < armyToUse:
                logbook.info(f'HV+: {repr(tile)} - team[{currentCycleStats.team}] SKIP, army {tile.army} < armyToUse {armyToUse}')
                armyToUse = tile.army
                delta = tile.army - 1
                # eg we gained vision of what we thought was a 5, and its actually a 1, this is triggered with a 3

            gathQueue = self.get_player_gather_queue(tile.player)

            ungatheredQueueAmount = 0
            if tile.isCity or tile.isGeneral:
                # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_conserve_full_fog_army_through_general_reveal:
                # a revealed city/general's raw army must leave the hidden pools exactly once.
                # Treat the reveal itself as the emergence deduction instead of first subtracting
                # the full amount from the city pool and then subtracting army - 1 again as a
                # large-tile emergence.
                logbook.info(f'HV+: {repr(tile)} - team[{currentCycleStats.team}] city/gen revealed, deducting {armyToUse} once from fog pools.')
                emergenceArmy = armyToUse
            else:
                # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_conserve_full_fog_army_through_general_reveal:
                # a revealed non-city can contain both gathered army and an unmoved ungathered
                # tile. Reconcile the inferred ungathered portion with the queue first, then only
                # deduct the remainder as gathered/emergent army (for example a revealed 4 built
                # on an unmoved queued 2 deducts 2 gathered army, not all 3 movable army).
                ungatheredQueueAmount = self._infer_and_remove_revealed_ungathered_amount(tile.player, armyToUse)
                logbook.info(f'HV+: {repr(tile)} - removing inferred ungathered queue amount {ungatheredQueueAmount} of revealed army {armyToUse}, queueLen {gathQueue.length}, fogTileCount {fogTileCount} - fogCityCount {fogCityCount}')
                emergenceArmy = max(0, armyToUse - ungatheredQueueAmount)

            if emergenceArmy > 0:
                logbook.info(f'HV+: {repr(tile)} - team[{currentCycleStats.team}] tile revealed {armyToUse}, reducing fog army by {emergenceArmy} emergenceArmy after queue/city reconciliation.')
                self.notify_emerged_army(tile, tile.player, emergenceArmy)

    def _handle_vision_losses(self, currentCycleStats: CycleStatsData):
        """
        The tiles we lost vision of in the fog should have already had any increments applied to them by the map class,
         so we should put it in the gather queue AFTER we do any gather-queue-increment stuff.

        @param currentCycleStats:
        @return:
        """
        for tile in self._vision_losses:
            if tile.player not in currentCycleStats.players:
                continue

            playerGathQueue = self.get_player_gather_queue(tile.player)

            gathCutoff = 2
            if playerGathQueue.gatherable_length > 0:
                gathCutoff = playerGathQueue.peek_next_highest() * 1.5

            if tile.isCity or tile.isGeneral:
                logbook.info(f'V-: {repr(tile)} - p{tile.player} city/gen vision lost, adding that amount to fog city army')
                # TODO do we actually want this? Feels like we should only track this for unknown cities, since we're
                #  already incrementing THESE cities directly as we know where they are, and armyTracker fog emergence
                #  already reduces them...?
                currentCycleStats.approximate_fog_city_army += tile.army - 1
            elif tile.army > gathCutoff:
                # then immediately count this as gathered army and put a 1 in the queue, instead.
                # TODO track BFS movement through the fog of this amount instead of immediately making it available as
                #  a flank threat instead, since we know where it last was...?
                # TODO Why do this at all? Make them spend one turn gathering these large tiles to include them in army, why not...?
                logbook.info(f'V-: {repr(tile)} - p{tile.player} large tile {tile.army} > gathCutoff {gathCutoff:.1f}, so counting towards fog army. Counting tile as gatherable 1')
                currentCycleStats.approximate_fog_army_available_total += tile.army - 1
                currentCycleStats.approximate_fog_army_available_total_true += tile.army - 1

                # They DIDNT gather this this cycle (or if they did it was already recorded) so DONT do the below.
                # currentCycleStats.approximate_army_gathered_this_cycle += tile.army - 1

                playerGathQueue.append(1)
            else:
                logbook.info(f'V-: {repr(tile)} - p{tile.player} vision lost, adding {tile.army} to the gather queue.')
                self.insert_amount_into_player_gather_queue(tile.player, tile.army)

    def _remove_queued_gather_closest_to_amount(self, player: int, tileAmount: int, leaveOne: bool) -> int:
        """Returns the amount that was actually removed."""
        q = self.get_player_gather_queue(player)

        return q.remove_queued_gather_closest_to_amount(tileAmount, leaveOne=leaveOne)

    def _try_remove_queued_gather_for_amount(self, player: int, tileAmount: int, leaveOne: bool) -> bool:
        q = self.get_player_gather_queue(player)

        return q.try_remove_queued_gather_for_exact_amount(tileAmount, leaveOne=leaveOne)

    def insert_amount_into_player_gather_queue(self, player: int, tileAmount: int):
        q = self.get_player_gather_queue(player)

        q.append(tileAmount)

    def calculate_team_fog_tile_data(self, team: int) -> typing.Tuple[int, int, int, int]:
        """
        Returns fogTileCount, fogArmyAmount, fogCityCount, playerCountAliveOnTeam
        @param team:
        @return:
        """
        fogTileCount = 0
        fogArmyAmount = 0
        playerCountAliveOnTeam = 0
        fogCityCount = 0
        for player in self.map.players:
            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_transfer_gather_queue_and_fog_pools_on_enemy_capture
            # _players_killed_before_dead_flag covers the one-turn gap between a
            # player_capture event and the map's Player.dead flag catching up.
            if player.dead or player.index in self._players_killed_before_dead_flag:
                continue
            if not self._team_lookup_by_player[player.index] == team:
                continue

            playerCountAliveOnTeam += 1
            playerFogTileCount, playerFogArmyAmount, playerFogCityCount = self.calculate_player_fog_tile_data(player.index)

            fogTileCount += playerFogTileCount
            fogArmyAmount += playerFogArmyAmount
            fogCityCount += playerFogCityCount

        return fogTileCount, fogArmyAmount, fogCityCount, playerCountAliveOnTeam

    def calculate_player_fog_tile_data(self, playerIndex: int) -> typing.Tuple[int, int, int]:
        """
        Returns fogTileCount, fogArmyAmount, fogCityCount
        @param playerIndex:
        @return:
        """
        player = self.map.players[playerIndex]
        playerFogTileCount = player.tileCount
        playerFogArmyAmount = player.score
        playerFogCityCount = player.cityCount
        for tile in player.tiles:
            if tile.visible:
                playerFogTileCount -= 1
                playerFogArmyAmount -= tile.army
                if tile.isGeneral or tile.isCity:
                    playerFogCityCount -= 1

        return playerFogTileCount, playerFogArmyAmount, playerFogCityCount

    def _include_city_bonus(self, currentCycleStats: CycleStatsData):
        fogTileCount, fogArmyAmount, fogCityCount, playerCountAliveOnTeam = self.calculate_team_fog_tile_data(currentCycleStats.team)

        currentCycleStats.approximate_fog_city_army += fogCityCount

    def _check_available_fog_army(self, currentCycleStats: CycleStatsData, forceFullArmyUsageFirst: bool = False):
        if currentCycleStats.approximate_fog_army_available_total >= 0:
            return

        pulled = self.pull_team_fog_army_from_fog_cities(
            currentCycleStats.team,
            amount=0 - currentCycleStats.approximate_fog_army_available_total,
            pullFullCityWorth=not forceFullArmyUsageFirst
        )

        currentCycleStats.approximate_fog_army_available_total += pulled
        currentCycleStats.approximate_fog_army_available_total_true += pulled

    def pull_team_fog_army_from_fog_cities(
            self,
            team: int,
            amount: int,
            pullFullCityWorth: bool = False
    ) -> int:
        """
        Removes and returns some amount of fog city army.

        @param team:
        @param amount:
        @param pullFullCityWorth: If true, will not gather partial cities. So may return more than asked for.
        @return: If pullFullCityWorth will return 'amount' if enough is available, otherwise will return however much is available and set fog cities to zero.
        """

        currentCycleStats = self.current_team_cycle_stats[team]

        return self._internal_pull_team_fog_army_from_fog_cities(currentCycleStats, amount, pullFullCityWorth)

    def pull_player_fog_army_from_fog_cities(
            self,
            player: int,
            amount: int,
            pullFullCityWorth: bool = False
    ) -> int:
        """
        Removes and returns some amount of fog city army.

        @param player:
        @param amount:
        @param pullFullCityWorth: If true, will not gather partial cities. So may return more than asked for.
        @return: If pullFullCityWorth will return 'amount' if enough is available, otherwise will return however much is available and set fog cities to zero.
        """

        return self.pull_team_fog_army_from_fog_cities(self._team_indexes[player], amount, pullFullCityWorth)

    def _internal_pull_team_fog_army_from_fog_cities(
            self,
            currentCycleStats: CycleStatsData,
            amount: int,
            pullFullCityWorth: bool = False
    ) -> int:
        """
        Removes and returns some amount of fog city army.
        TODO eventually this should 'gather' individual fog cities instead of just pulling from the ratiod pool like it does now.

        @param currentCycleStats:
        @param amount:
        @param pullFullCityWorth: If true, will not gather partial cities. So may return more than asked for.
        @return: If pullFullCityWorth will return 'amount' if enough is available, otherwise will return however much is available and set fog cities to zero.
        """

        fogCityOriginalAmount = currentCycleStats.approximate_fog_city_army

        if fogCityOriginalAmount <= 0:
            return 0

        if fogCityOriginalAmount <= amount:
            currentCycleStats.approximate_fog_city_army = 0
            return fogCityOriginalAmount

        if not pullFullCityWorth:
            currentCycleStats.approximate_fog_city_army -= amount
            return amount

        # otherwise, we need to pull a full fog city worth of army.
        fogTileCount, fogArmyAmount, fogCityCount, playerCountAliveOnTeam = self.calculate_team_fog_tile_data(currentCycleStats.team)

        if fogCityCount <= 0:
            return 0

        armyPerFogCity = fogCityOriginalAmount // fogCityCount
        if armyPerFogCity <= 0:
            return 0

        # UnitTests/test_OpponentTracker.py::OpponentTrackerAccountingUnitTests.test_should_return_full_city_pull_amount_without_double_counting_it:
        # this helper owns removing city army and returning the amount pulled; callers own adding
        # that amount to mobile fog pools. The old loop both mutated the mobile pool here and fell
        # off without returning it, so fixing the missing return without removing the mutation
        # would double-count every full-city pull.
        pulled = 0
        remainingDeficit = amount
        for i in range(fogCityCount):
            if remainingDeficit <= 0 or currentCycleStats.approximate_fog_city_army <= 0:
                break

            logbook.info(
                f'FogCheck: team[{currentCycleStats.team}] approximate_fog_army_available_total {currentCycleStats.approximate_fog_army_available_total} <= 0 (true was {currentCycleStats.approximate_fog_army_available_total_true}), pulling from fog cities which each are estimated at armyPerFogCity {armyPerFogCity}')

            pullAmount = min(armyPerFogCity, currentCycleStats.approximate_fog_city_army)
            pulled += pullAmount
            remainingDeficit -= armyPerFogCity
            currentCycleStats.approximate_fog_city_army -= pullAmount

        return pulled

    def get_all_player_fog_tile_count_dict(self) -> typing.Dict[int, typing.Dict[int, int]]:
        gatherValueCountsByPlayer = {}
        for player in self.map.players:
            gatherValueCountsByPlayer[player.index] = self.get_player_gather_queue(player.index).get_amount_dict()

        return gatherValueCountsByPlayer

    def get_player_fog_tile_count_dict(self, playerIndex: int) -> typing.Dict[int, int]:
        player = self.map.players[playerIndex]
        return self.get_player_gather_queue(player.index).get_amount_dict()

    def get_max_possible_general_army_after_emergence(self, playerIndex: int, emergenceAmount: int) -> int:
        currentCycleStats = self.get_current_cycle_stats_by_player(playerIndex)
        if currentCycleStats is None:
            return -1

        fogArmy = currentCycleStats.approximate_fog_army_available_total - abs(emergenceAmount)
        fogCityArmy = currentCycleStats.approximate_fog_city_army
        while fogArmy < 0 and fogCityArmy > 1:
            cityArmyPulled = fogCityArmy // 2
            fogArmy += cityArmyPulled
            fogCityArmy -= cityArmyPulled

        if fogArmy < 0:
            fogArmy = 0
        if fogCityArmy < 0:
            fogCityArmy = 0

        _, __, fogCityCount = self.calculate_player_fog_tile_data(playerIndex)
        return fogArmy + max(0, fogCityArmy - fogCityCount)

    def _check_missing_fog_gather_tiles(self, currentCycleStats: CycleStatsData):
        for playerIdx in currentCycleStats.players:
            playerFogTileCount, playerFogArmyAmount, playerFogCityCount = self.calculate_player_fog_tile_data(playerIdx)
            # we dont include their cities in the gatherable tile list
            playerFogGathTileCount = max(0, playerFogTileCount - playerFogCityCount)
            queue = self.get_player_gather_queue(playerIdx)
            while queue.length < playerFogGathTileCount:
                logbook.error(f'CheckMissingFogGath: p{playerIdx} team[{currentCycleStats.team}] is missing fog tiles (q {queue.length} vs actual {playerFogGathTileCount})...? Adding a 1')
                queue.append(1)
                # Tests/test_FFA.py::FFATests.test_should_preserve_captured_fog_army_after_late_capture_message
                # while a zeroed victim awaits its capture text, the land they just lost
                # already counts as the killer's fog tiles, so this tops their queue up
                # with placeholder 1s that the delayed transfer must remove again (the
                # real halved queue entries arrive with the snapshot instead).
                if len(self._unresolved_player_captures) > 0:
                    self._capture_placeholder_counts[playerIdx] += 1

            # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_conserve_full_fog_army_through_general_reveal:
            # the queue has one baseline entry per hidden non-city tile by invariant. Reveal and
            # capture inference can leave phantom entries behind; keeping them makes even the
            # minimum possible hidden raw army exceed the scoreboard, which validation then
            # converts into impossible negative gathered fog army. Enforce the same count
            # invariant in the existing missing-tile reconciliation pass instead of only adding
            # missing entries. Remove the smallest entries first because a count-only excess is
            # most commonly duplicated baseline land, and this destroys the least plausible
            # ungathered excess information.
            while queue.length > playerFogGathTileCount:
                removedTileSize = queue.pop_next_lowest()
                if removedTileSize < 0:
                    raise AssertionError(f'CheckMissingFogGath: p{playerIdx} team[{currentCycleStats.team}] queue length {queue.length} exceeded actual {playerFogGathTileCount}, but no queue entry could be removed')
                logbook.error(f'CheckMissingFogGath: p{playerIdx} team[{currentCycleStats.team}] had extra fog tiles (q {queue.length + 1} vs actual {playerFogGathTileCount})...? Removing a {removedTileSize}')

    def get_current_cycle_stats_by_player(self, player: int) -> CycleStatsData:
        return self.current_team_cycle_stats[self._team_lookup_by_player[player]]

    def get_current_team_scores_by_player(self, player: int) -> TeamStats:
        return self.current_team_scores[self._team_lookup_by_player[player]]

    def record_neutral_city_capture_army_spent(self, player: int, armySpent: int):
        stats = self.get_current_cycle_stats_by_player(player)
        if stats is None:
            return

        if armySpent <= 0:
            return

        stats.neutral_city_army_spent += armySpent

    def record_neutral_city_capture_gather_time(self, player: int, amountSpentToCapCity: int, gatherMoveCount: int, gatheredArmyAmount: int):
        stats = self.get_current_cycle_stats_by_player(player)
        if stats is None:
            return

        if amountSpentToCapCity <= 0 or gatherMoveCount <= 0 or gatheredArmyAmount <= 0:
            return

        howMuchGatherTimeWasForCity = min(1.0, amountSpentToCapCity / gatheredArmyAmount)
        stats.moves_spent_gathering_neutral_city_capture += int(math.ceil(gatherMoveCount * howMuchGatherTimeWasForCity))

    def _execute_emergence(self, currentCycleStats: CycleStatsData, tile: Tile, emergence: int, player: int):
        if player == -2:
            player = tile.player

        # Tests: Tests/test_GeneralTrade.py - a team's stats can be absent on
        # the first analysis pass for it (e.g. map loaded mid-cycle); read the
        # legitimate live scoreboard rather than silently dropping the event.
        teamScores = self.current_team_scores[currentCycleStats.team]
        if teamScores is None:
            teamScores = self.map.get_team_stats_by_team_id(currentCycleStats.team)
        cityDistanceWasteApprox = max(0, 3 * (teamScores.cityCount - 1)) - max(0, 6 * (teamScores.cityCount - 2))
        cityOffset = currentCycleStats.approximate_fog_city_army - cityDistanceWasteApprox
        teamTotalFogEmergenceEstAvailableTrue = currentCycleStats.approximate_fog_army_available_total_true + cityOffset
        teamTotalFogEmergenceEstAvailable = currentCycleStats.approximate_fog_army_available_total + cityOffset

        visibleArmyLarge = 0
        for pIdx in teamScores.livingPlayers:
            teamPlayer = self.map.players[pIdx]
            tileCutoff = self.assumed_player_average_tile_values[pIdx] * 1.5 + 1.0
            for t in teamPlayer.tiles:
                if not t.visible:
                    continue
                if t.army <= tileCutoff:
                    continue
                if t.isCity:
                    continue
                if t == tile:
                    visibleArmyLarge += max(1, tile.army - emergence) - 1
                    continue

                visibleArmyLarge += tile.army - 1

        possibleArmyTrue = teamTotalFogEmergenceEstAvailableTrue + visibleArmyLarge
        possibleArmy = teamTotalFogEmergenceEstAvailable + visibleArmyLarge

        efficiencyRatio = 1.00
        if possibleArmy > 0:
            efficiencyRatio = (emergence + visibleArmyLarge) / possibleArmy
        efficiencyRatioTrue = 1.00
        if possibleArmyTrue > 0:
            efficiencyRatioTrue = (emergence + visibleArmyLarge) / possibleArmyTrue

        if self.view_info:
            self.view_info.add_info_line(f'team{teamScores.teamId} emg {emergence} from {tile}: {visibleArmyLarge} visArmy, effRat {efficiencyRatio:.3f} ({efficiencyRatioTrue:.3f}), possibleArmy {possibleArmy} (true {possibleArmyTrue})')
        if not tile.delta.gainedSight and tile.delta.oldOwner != tile.delta.newOwner:
            self.set_player_known_move_type(tile.delta.newOwner, PlayerMoveCategory.VisibleCapture)

        gen = self.map.players[self.map.player_index].general
        # mainAttackThresh = teamTotalFogEmergenceEst * 0.7
        if efficiencyRatio > 0.7:
            self.set_player_attack_timing(
                player,
                self.map.turn,
                self.map.get_distance_between(gen, tile),
                # emergence=emergence,
                efficiencyRatio=efficiencyRatio,
                efficiencyRatioTrue=efficiencyRatioTrue)

        # .90 seemed high
        thresh = (teamTotalFogEmergenceEstAvailable - 1) * 0.87
        fullFogReset = False
        if emergence > thresh and (not tile.delta.gainedSight or emergence > 4):
            logbook.info(
                f'E+: fullFogReset - emergence {emergence} > thresh {thresh:.1f} (based on teamTotalFogEmergenceEst {teamTotalFogEmergenceEstAvailable})')
            if emergence > teamTotalFogEmergenceEstAvailable:
                msg = f'UNDEREST OppTrack BY {emergence - teamTotalFogEmergenceEstAvailable}! E+: fullFogReset - emergence {emergence} > thresh {thresh:.1f} (based on teamTotalFogEmergenceEst {teamTotalFogEmergenceEstAvailable})'
                logbook.error(msg)
                if self.view_info is not None:
                    self.view_info.add_info_line(msg)
                    self.view_info.add_targeted_tile(tile, TargetStyle.ORANGE)
            fullFogReset = True
            # where the fuck did the magic -4 and + 2 below come from?
            if emergence >= teamTotalFogEmergenceEstAvailable + cityDistanceWasteApprox - 4 and not (tile.delta.gainedSight and tile.army < emergence):
                maxDist = max(1, teamTotalFogEmergenceEstAvailable + cityDistanceWasteApprox - emergence + 2) * 2
                # Tests: Tests/test_GeneralTrade.py::test_sim__general_trade__continued_play -
                # our own general position is always known, so emergence
                # ACCOUNTING still applies for self above, but
                # uncertain-general-position inference is only meaningful for
                # other players: never notify our own ArmyTracker eliminator
                # (it asserts on self). Domain eligibility boundary, not error
                # suppression - the assertions inside general inference stay.
                if player != self.map.player_index:
                    self.view_info.add_info_line(f'BC emgnce {emergence} VS teamTotalFogEmergenceEst {teamTotalFogEmergenceEstAvailable}+cityWaste{cityDistanceWasteApprox}, CONF WITHIN {maxDist} general limit to {tile}')
                    self.send_general_distance_notification(maxDist, tile, generalConfidence=teamScores.cityCount == 1, emergingPlayer=player)

        logbook.info(
            f'E+: {repr(tile)} - p{player} team[{currentCycleStats.team}] emergence {emergence} reducing approximate_fog_army_available_total')

        currentCycleStats.approximate_fog_army_available_total -= emergence
        currentCycleStats.approximate_fog_army_available_total_true -= emergence

        # UnitTests/test_OpponentTracker.py::OpponentTrackerAccountingUnitTests.test_should_pull_only_emergence_deficit_from_fog_cities:
        # a large emergence that overdraws gathered fog army has only proven that the deficit
        # came from cities. Small one/two-army reposition emergences are usually land movement;
        # cracking a city for each one drains the city pool even when no city gather happened.
        if currentCycleStats.approximate_fog_army_available_total < 0 and currentCycleStats.approximate_fog_city_army > 0:
            deficit = 0 - currentCycleStats.approximate_fog_army_available_total
            if deficit > FOG_CITY_SMALL_EMERGENCE_PULL_THRESHOLD:
                logbook.info(
                    f'  E+: {repr(tile)} - p{player} team[{currentCycleStats.team}] emergence {emergence} brought approximate_fog_army_available_total {currentCycleStats.approximate_fog_army_available_total} below 0, using city values')
                pulled = self._internal_pull_team_fog_army_from_fog_cities(currentCycleStats, deficit, pullFullCityWorth=False)
                currentCycleStats.approximate_fog_army_available_total += pulled
                currentCycleStats.approximate_fog_army_available_total_true += pulled

        if fullFogReset:
            if currentCycleStats.approximate_fog_army_available_total + currentCycleStats.approximate_fog_city_army - 6 * teamScores.cityCount > teamTotalFogEmergenceEstAvailable * 0.1:
                currentCycleStats.approximate_fog_army_available_total = 0
                # TODO better estimation of city distances to gather path
                currentCycleStats.approximate_fog_city_army = 3 * teamScores.cityCount + max(0, (10 * teamScores.cityCount - 2))
                # TODO figure out how many incorrect assumption gathered tiles we assumed and put them back in the queue...?

        if currentCycleStats.approximate_fog_army_available_total < 0:
            self.view_info.add_info_line(f'team{currentCycleStats.team} approximate_fog_army_available_total NEG?? {currentCycleStats.approximate_fog_army_available_total} setting 0')
            currentCycleStats.approximate_fog_army_available_total = 0
        if currentCycleStats.approximate_fog_army_available_total_true < 0:
            self.view_info.add_info_line(f'team{currentCycleStats.team} approximate_fog_army_available_total_true NEG?? {currentCycleStats.approximate_fog_army_available_total_true} setting 0')
            currentCycleStats.approximate_fog_army_available_total_true = 0
        if currentCycleStats.approximate_fog_city_army < 0:
            self.view_info.add_info_line(f'team{currentCycleStats.team} approximate_fog_city_army NEG?? {currentCycleStats.approximate_fog_city_army} setting 0')
            currentCycleStats.approximate_fog_city_army = teamScores.cityCount

    def _estimate_neutral_city_capture_gather_turns(self, stats: CycleStatsData) -> int:
        if stats.moves_spent_gathering_neutral_city_capture > 0:
            return stats.moves_spent_gathering_neutral_city_capture

        if stats.neutral_city_army_spent <= 0 or stats.approximate_army_gathered_this_cycle <= 0:
            return 0

        turnsSpentGathering = stats.moves_spent_gathering_fog_tiles + stats.moves_spent_gathering_visible_tiles
        if turnsSpentGathering <= 0:
            return 0

        estimatedTurns = (stats.neutral_city_army_spent * turnsSpentGathering + stats.approximate_army_gathered_this_cycle - 1) // stats.approximate_army_gathered_this_cycle
        return min(turnsSpentGathering, estimatedTurns)

    def check_gather_move_differential(self, player: int, otherPlayer: int) -> int:
        """Positive means we spent more turns gathering, negative means they did."""
        playerStats = self.get_current_cycle_stats_by_player(player)
        otherPlayerStats = self.get_current_cycle_stats_by_player(otherPlayer)
        if playerStats is None or otherPlayerStats is None:
            return 0

        playerTurnsSpentGathering = playerStats.moves_spent_gathering_fog_tiles + playerStats.moves_spent_gathering_visible_tiles - self._estimate_neutral_city_capture_gather_turns(playerStats)
        otherPlayerTurnsSpentGathering = otherPlayerStats.moves_spent_gathering_fog_tiles + otherPlayerStats.moves_spent_gathering_visible_tiles - self._estimate_neutral_city_capture_gather_turns(otherPlayerStats)

        return playerTurnsSpentGathering - otherPlayerTurnsSpentGathering

    def get_approximate_greedy_turns_available(self, againstPlayer: int, ourArmyNonIncrement: int, opponentArmyOffset: int = 0) -> int:
        stats = self.get_current_cycle_stats_by_player(againstPlayer)
        ourStats = self.get_current_cycle_stats_by_player(self.map.player_index)
        ourScores = self.get_current_team_scores_by_player(self.map.player_index)

        ourCities = ourScores.cityCount

        if stats is None:
            return 20

        # NOTE WE DONT USE self.get_approximate_fog_army_risk because we need to iterate per turn to find the crossover sketchy point
        armyRisk = stats.approximate_fog_army_available_total + opponentArmyOffset

        inTurns = self.map.remainingCycleTurns
        cityLimitByNow = self.estimate_fog_city_usage_count_by_cycle_behavior(againstPlayer, inTurns=0)

        cityLimitByEnd = self.estimate_fog_city_usage_count_by_cycle_behavior(againstPlayer, inTurns=inTurns)

        cityTotalArmyStart = self.get_next_fog_city_amounts(againstPlayer, cityLimit=cityLimitByNow)
        cityTotalArmyEnd = self.get_next_fog_city_amounts(againstPlayer, cityLimit=cityLimitByEnd)

        perMissingCityArmyDiff = 0
        if cityLimitByEnd != cityLimitByNow:
            perMissingCityArmyDiff = (cityTotalArmyEnd - cityTotalArmyStart) / (cityLimitByEnd - cityLimitByNow)

        armyRisk += cityTotalArmyStart

        gatherOffset = 0

        turn = self.map.turn
        logbook.info(f'get_approximate_greedy_turns_available: initial armyRisk {armyRisk} at turn {turn} ')
        logbook.info(f'    based on {stats.approximate_fog_city_army} fog city army factored by {cityLimitByNow}/{stats.fog_city_count} now-cities + approxFogArmy {stats.approximate_fog_army_available_total} + opponentArmyOffset {opponentArmyOffset}')
        remainingCycleTime = self.map.remainingCycleTurns
        enScores = self.get_current_team_scores_by_player(againstPlayer)
        queueLists = [self._gather_queues_new_by_player[p].as_tile_list() for p in stats.players]

        logEntries = [f'Running get_approximate_greedy_turns_available\r\n    againstPlayer {againstPlayer}, ourArmyNonIncrement {ourArmyNonIncrement}, cityTotalStart {cityTotalArmyStart}, cityTotalEnd {cityTotalArmyEnd}, opponentArmyOffset {opponentArmyOffset}. Opponent starting army risk: {armyRisk}, city total {cityTotalArmyStart}->{cityTotalArmyEnd}']
        i = 0
        # so lets see, if we assume players waited to gather cities till near the end we still can only increase cities
        # curCityIncrement
        addlCityTurn = self.map.turn % self.approximate_per_city_gather_distance
        enCurrentCitiesUsed = cityLimitByNow
        while turn < self.map.turn + 100:
            # we count up
            if turn & 1 == 0:
                armyRisk += enCurrentCitiesUsed
                # TODO probably should just be our cities in play + general?
                ourArmyNonIncrement += ourCities

            if addlCityTurn >= self.approximate_per_city_gather_distance:
                addlCityTurn -= self.approximate_per_city_gather_distance
                if enCurrentCitiesUsed < cityLimitByEnd:
                    enCurrentCitiesUsed += 1
                    armyRisk += perMissingCityArmyDiff
                    logEntries.append(f't{turn}, usArmy {ourArmyNonIncrement}, theirArmy {armyRisk} (added another fog city for {perMissingCityArmyDiff:.0f} addl army)')

            if remainingCycleTime == 0:
                # armyRisk += cityTotal
                gatherOffset += 1
                remainingCycleTime = 50

            for q in queueLists:
                if i < len(q):
                    armyRisk += q[i] - 1 + gatherOffset
                else:
                    armyRisk += gatherOffset

            # logEntries.append(f't{turn}, usArmy {ourArmyNonIncrement}, theirArmy {armyRisk}')

            if armyRisk > ourArmyNonIncrement:
                logEntries.append(f'BROKE EVEN at t{turn}, usArmy {ourArmyNonIncrement}, theirArmy {armyRisk}. Returning.')
                break

            i += 1
            turn += 1
            addlCityTurn += 1

        if ourStats is not None:
            turnsWeSpentCappingCities = self._estimate_neutral_city_capture_gather_turns(ourStats)
            if turnsWeSpentCappingCities != 0:
                logEntries.append(f'reducing greed turns {i} by turnsWeSpentCappingCities {turnsWeSpentCappingCities}')
                i -= turnsWeSpentCappingCities
        if i < 0:
            i = 0

        logbook.info('\n'.join(logEntries))
        return i

    def get_approximate_fog_army_risk(self, player: int, cityLimit: int | None = None, inTurns: int = 0, logContext: str | None = None) -> int:
        """Very fast, does not do any searches"""
        stats = self.get_current_cycle_stats_by_player(player)
        if stats is None:
            if logContext is not None:
                logbook.info(f'FOG_ARMY_RISK context={logContext} player={player} stats=None result=0')
            return 0

        armyRisk = stats.approximate_fog_army_available_total
        startingArmyRisk = armyRisk
        requestedCityLimit = cityLimit
        if cityLimit is None:
            # we assume one city per 6 turns spent gathering
            cityLimit = self.estimate_fog_city_usage_count_by_cycle_behavior(player, inTurns)
        else:
            cityLimit = min(cityLimit, stats.fog_city_count)

        cityTotal = self.get_fog_city_risk_in_turns_by_cycle_behavior(player, inTurns=inTurns, cityLimit=cityLimit)

        armyRisk += cityTotal

        gatherOffset = 0
        cityIncomeTotal = 0
        gatherQueueTotal = 0

        pTileQueueLists = [self.get_player_gather_queue(pIndex).as_tile_list(includeOnesAndZeros=False) for pIndex in stats.players]

        if inTurns > 0:
            remainingCycleTime = self.map.remainingCycleTurns
            enScores = self.get_current_team_scores_by_player(player)
            for i in range(inTurns):
                if (i + remainingCycleTime) & 1 == 0:
                    cityIncome = min(cityLimit, enScores.cityCount)
                    cityIncomeTotal += cityIncome
                    armyRisk += cityIncome

                if i > remainingCycleTime:
                    # TODO neither of these seemed right, the heck? we already have the gather offset here, why would we ALSO increment the full thing...?
                    # armyRisk += inTurns - remainingCycleTime
                    # armyRisk += cityTotal  # This was DEFINITELY wrong, as it doubled the amount of army we gathered from cities, lmao
                    gatherOffset += 1
                    remainingCycleTime += 50

                for tList in pTileQueueLists:
                    if i < len(tList):
                        gatherQueueValue = tList[i] - 1 + gatherOffset
                        gatherQueueTotal += gatherQueueValue
                        armyRisk += gatherQueueValue

        if logContext is not None:
            logbook.info(
                f'FOG_ARMY_RISK player={player} inTurns={inTurns} result={armyRisk} context={logContext}'
                f'\r\n    requestedCityLimit={requestedCityLimit} derivedCityLimit={cityLimit} '
                f'fogCityCount={stats.fog_city_count} approximatePerCityGatherDistance={self.approximate_per_city_gather_distance} '
                f'\r\n    movesSpentGatheringFogTiles={stats.moves_spent_gathering_fog_tiles} '
                f'startingFogArmy={startingArmyRisk} fogCityArmyTotal={stats.approximate_fog_city_army} '
                f'\r\n    fogCityContribution={cityTotal} futureCityIncome={cityIncomeTotal} '
                f'gatherQueueContribution={gatherQueueTotal} playerQueueCount={len(pTileQueueLists)} '
                f'queueLengths={[len(q) for q in pTileQueueLists]}'
            )

        return armyRisk

    def get_next_fog_city_amounts(self, player: int, cityLimit: int) -> int:
        """Returns the amount of army expected to be gatherable from up to cityLimit fog cities RIGHT NOW."""

        cycleStats = self.get_current_cycle_stats_by_player(player)
        if cycleStats is None:
            raise ValueError(f"Player {player} has no cycle stats available")

        # TODO replace this with a queue system for cities too, instead.
        totalAmt = cycleStats.approximate_fog_city_army

        cityCount = cycleStats.fog_city_count
        if cityCount == 0:
            return 0
        if cityCount <= cityLimit:
            # we say each city costs about 6 moves to gather and we leave behind 1 army per 2 moves so we have to leave behind cityLimit * 3 army
            cityDistanceLeftBehindArmy = int((SearchUtils.fast_sum(cityCount) * self.approximate_per_city_gather_distance) / 2)
            return max(0, totalAmt - cityDistanceLeftBehindArmy)

        amtPerCity = totalAmt // cityCount

        # # TODO we tend to grab the larger cities first, so if we're gathering 3/6 they will likely have more than half of all the army i have on cities. We should weight for that.
        # limitRat = cityLimit / cityCount

        # we say each city costs about 6 moves to gather so we have to leave behind cityLimit * 3 army
        cityDistanceLeftBehindArmy = int(SearchUtils.fast_sum(cityLimit) * self.approximate_per_city_gather_distance / 2)

        return amtPerCity * cityLimit - cityDistanceLeftBehindArmy

    def get_predicted_attack_turn_by_dist_to_fog(self, forPlayer: int, distToEnemyFog: int):
        # TODO this needs to take into account the enemies historical emergence distances and timings.
        return self.map.remainingCycleTurns - distToEnemyFog - 5

    def notify_army_moved(self, army: Army):
        tile = army.tile
        if not army.visible and army.path:
            logbook.info(f"OT: Army Moved handler! Tile {repr(tile)}")
            self._moves_into_fog.append(army)

    def even_or_up_on_cities(self, againstPlayer: int = -2) -> bool:
        """

        @param againstPlayer:
        @return:
        """

        return self.up_on_cities(againstPlayer=againstPlayer, byNumber=0)

    def up_on_cities(self, againstPlayer: int = -2, byNumber: int = 1) -> bool:
        """

        @param againstPlayer:
        @param byNumber: emptyVal 1, the offset to subtract from our cities before comparing greater or equal.
        So, 2 cities vs 2 cities returns False with byNumber 1, True for byNumber 0.
        @return:
        """
        if againstPlayer == -2:
            againstPlayer = self.targetPlayer

        if againstPlayer == -1:
            return True

        ourStats = self.map.get_team_stats(self.map.player_index)

        enStats = self.map.get_team_stats(againstPlayer)

        return ourStats.cityCount - byNumber >= enStats.cityCount

    def winning_on_economy(self, byRatio: float = 1.0, cityValue: int = 30, againstPlayer: int = -2, offset: int = 0) -> bool:
        """

        @param byRatio:
        @param cityValue:
        @param againstPlayer:
        @param offset: Positive means more likely to return true, negative is less. Value in extra 'tiles' contributed.
        @return:
        """
        if againstPlayer == -2:
            againstPlayer = self.targetPlayer
        if againstPlayer == -1:
            return True

        ourStats = self.map.get_team_stats(self.map.player_index)

        enStats = self.map.get_team_stats(againstPlayer)

        playerEconValue = (ourStats.tileCount - ourStats.deserts + ourStats.cityCount * cityValue) + offset
        oppEconValue = (enStats.tileCount - enStats.deserts + enStats.cityCount * cityValue) * byRatio
        return playerEconValue >= oppEconValue

    def get_current_econ_ratio(self, cityValue: int = 25, againstPlayer: int = -2, offset: int = 0):
        """
        > 1.0 = we're winning, lower than 1.0 means opp is winning.
        @param cityValue:
        @param againstPlayer:
        @param offset: Positive means more likely to return true, negative is less. Value in extra 'tiles' contributed.
        @return:
        """
        if againstPlayer == -2:
            againstPlayer = self.targetPlayer
        if againstPlayer == -1:
            return True

        ourStats = self.map.get_team_stats(self.map.player_index)

        enStats = self.map.get_team_stats(againstPlayer)

        playerEconValue = (ourStats.tileCount + ourStats.cityCount * cityValue) + offset
        oppEconValue = (enStats.tileCount + enStats.cityCount * cityValue)

        return playerEconValue / oppEconValue

    def winning_on_tiles(self, byRatio: float = 1.0, againstPlayer: int = -2, offset: int = 0) -> bool:
        """

        @param byRatio:
        @param againstPlayer:
        @param offset: Positive means more likely to return true, negative is less. Value in extra 'tiles' contributed.
        @return:
        """

        return self.winning_on_economy(byRatio=byRatio, againstPlayer=againstPlayer, cityValue=0, offset=offset)

    def get_tile_differential(self, againstPlayer: int = -2) -> int:
        """
        Positive number means we're ahead, negative number means we're behind.
        @param againstPlayer:
        @return:
        """
        if againstPlayer == -2:
            againstPlayer = self.targetPlayer
        if againstPlayer == -1:
            return True

        ourStats = self.map.get_team_stats(self.map.player_index)

        enStats = self.map.get_team_stats(againstPlayer)

        return ourStats.tileCount - enStats.tileCount

    def winning_on_army(self, byRatio: float = 1.0, useFullArmy: bool = False, againstPlayer: int = -2, offset: int = 0) -> bool:
        """

        @param byRatio:
        @param useFullArmy:
        @param againstPlayer:
        @param offset:
        @return:
        """
        if againstPlayer == -2:
            againstPlayer = self.targetPlayer
        if againstPlayer == -1:
            return True

        ourStats = self.map.get_team_stats(self.map.player_index)

        enStats = self.map.get_team_stats(againstPlayer)

        targetArmy = enStats.standingArmy
        playerArmy = ourStats.standingArmy

        if useFullArmy:
            targetArmy = enStats.score
            playerArmy = ourStats.score

        winningOnArmy = playerArmy + offset >= targetArmy * byRatio
        # logbook.info(
        #     f"winning_on_army({byRatio}): playerArmy {playerArmy} >= targetArmy {targetArmy} (weighted {targetArmy * byRatio:.1f}) ?  {winningOnArmy}")
        return winningOnArmy

    def get_team_annihilated_fog(self, team: int) -> int:
        if team == -1:
            return 0

        return self.get_team_annihilated_fog_by_player(self._players_lookup_by_team[team][0])

    def get_team_annihilated_fog_by_player(self, player: int) -> int:
        if player == -1:
            return 0

        currentTeamStats = self.get_current_team_scores_by_player(player)
        playerObj = self.map.players[player]

        return self._get_team_annihilated_fog_internal(currentTeamStats, playerObj)

    def _get_team_annihilated_fog_internal(self, currentTeamStats: TeamStats, playerObj: Player) -> int:
        teamAnnihilatedFog = 0 - currentTeamStats.fightingDiff
        if self.map.is_player_on_team_with(self.map.player_index, playerObj.fighting_with_player):
            # then we captured their stuff?
            ourStats = self.map.players[playerObj.fighting_with_player]
            ourFightingDiff = ourStats.actualScoreDelta - ourStats.expectedScoreDelta
            teamAnnihilatedFog += ourFightingDiff

        return teamAnnihilatedFog

    def did_player_already_attack_this_round(self, player: int) -> bool:
        if player is None or player < 0 or player >= len(self.map.team_ids_by_player_index):
            return False

        team = self.map.team_ids_by_player_index[player]
        if team is None or team < 0 or team >= len(self.current_team_cycle_stats):
            return False

        stats = self.current_team_cycle_stats[team]
        if stats is None:
            return False


        # Tests/test_Expansion.py::ExpansionTests.test_should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s:
        # approximate_army_gathered_this_cycle is already decremented on fog captures/annihilation,
        # while army_annihilated_visible and army_annihilated_fog are positive totals of army spent
        # fighting this cycle. Subtracting them inverted the sign and made did_player_already_attack_this_round
        # return False after the opponent emerged and fought, triggering spurious FE fog overrides.
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
        # large visible non-city stacks count toward already-spent attack army using the same
        # per-player tile cutoff as _execute_emergence: when the big stack emerges, fogAvail
        # drops AND visible_army_large rises, flipping the comparison; when we intercept and
        # annihilate it, the same army transfers into army_annihilated_visible so the answer
        # stays True for the rest of the round.
        visible_army_large = 0
        players = getattr(self.map, 'players', None)
        avg_tile_values = getattr(self, 'assumed_player_average_tile_values', None)
        if players is not None:
            for pIdx in stats.players:
                if 0 <= pIdx < len(players):
                    teamPlayer = players[pIdx]
                    avg_val = avg_tile_values[pIdx] if avg_tile_values is not None and pIdx < len(avg_tile_values) else 1.5
                    tileCutoff = avg_val * 1.5 + 1.0
                    for t in teamPlayer.tiles:
                        if t.visible and not t.isCity and not t.isGeneral and t.army > tileCutoff:
                            visible_army_large += t.army - 1
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # army gathered in fog that has not emerged yet is pre-attack gathering, not committed
        # attack army: the t710 deathball gathered ~35 in fog while only ~31 remained unemerged,
        # so the raw comparison counted the same army twice and reported a phantom attack.
        unemerged_fog_army = max(0, stats._approximate_fog_army_available_total)
        committed_attack_army = (
            stats.approximate_army_gathered_this_cycle
            - unemerged_fog_army
            + stats.army_annihilated_visible
            + stats.army_annihilated_fog
            + visible_army_large
            # _assume_fog_empty_tile_capture_move decrements approximate_army_gathered_this_cycle
            # and increments this counter whenever a fog neutral capture draws from gathered army,
            # so adding it back prevents gathered drifting negative as the opponent expands in fog
            # (which flipped this check back to False mid-launch on y03CneSyk t81).
            + stats.number_assumed_two_expansions_that_may_be_fog_distance
        )

        if unemerged_fog_army + stats.approximate_fog_city_army // 2 <= committed_attack_army: # gathered // 2 ?
            return True
        return False

    def _validate_army_totals(self, curTurnScores: TeamStats, currentCycleStats: CycleStatsData):
        team = currentCycleStats.team
        sumArmy = 0

        for player in currentCycleStats.players:
            playerSumArmy = 0
            for tile in self.map.players[player].tiles:
                if tile.visible:
                    playerSumArmy += tile.army

            playerSumArmy += self.get_player_gather_queue(player).total_sum

            logbook.info(f'Validating team {team} totals, p{player}: {playerSumArmy}')
            sumArmy += playerSumArmy

        sumWithFog = sumArmy + currentCycleStats.approximate_fog_city_army + currentCycleStats.approximate_fog_army_available_total

        logbook.info(f'Validating team {team} totals, sumArmy {sumArmy} total {sumWithFog}/{curTurnScores.score} (fog {currentCycleStats.approximate_fog_army_available_total}, city {currentCycleStats.approximate_fog_city_army})')

        while sumWithFog < curTurnScores.score:
            badDiff = curTurnScores.score - sumWithFog
            if self.view_info:
                self.view_info.add_info_line(f'++++OT t{team} sumWithFog {sumWithFog} < score {curTurnScores.score} (fog {currentCycleStats.approximate_fog_army_available_total}, city {currentCycleStats.approximate_fog_city_army})')
                self.view_info.add_info_line(f"++++LOW fixme, diff {badDiff}")
            if currentCycleStats.approximate_fog_army_available_total < 0:
                sumWithFog -= currentCycleStats.approximate_fog_army_available_total
                currentCycleStats.approximate_fog_army_available_total = 0
            elif currentCycleStats.approximate_fog_city_army < curTurnScores.cityCount:
                sumWithFog -= currentCycleStats.approximate_fog_city_army
                sumWithFog += curTurnScores.cityCount
                currentCycleStats.approximate_fog_city_army = curTurnScores.cityCount
            else:
                # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_discount_inferred_city_gathering_across_round_bonus:
                # low score-conservation corrections are usually ungathered hidden tile army that
                # the perfect-gather assumption overcredited to mobile fog army. Restore that
                # excess to the gather queue first instead of manufacturing immediately usable
                # fog army; only queue representation failure should spill into the mobile pool.
                remainingBadDiff = badDiff
                for player in currentCycleStats.players:
                    if remainingBadDiff <= 0:
                        break

                    gatherQueue = self.get_player_gather_queue(player)
                    queueIncrease = gatherQueue.increase_excess_by_raising_smallest_tiles(remainingBadDiff)
                    if queueIncrease <= 0:
                        continue

                    sumArmy += queueIncrease
                    sumWithFog += queueIncrease
                    remainingBadDiff -= queueIncrease

                if remainingBadDiff > 0:
                    currentCycleStats.approximate_fog_army_available_total += remainingBadDiff
                    sumWithFog += remainingBadDiff
                # sumWithFog = curTurnScores.score

            if self.view_info:
                self.view_info.add_info_line(f'++++FIXED sumWithFog {sumWithFog} score {curTurnScores.score} - fog {currentCycleStats.approximate_fog_army_available_total}, city {currentCycleStats.approximate_fog_city_army}')

        while sumWithFog > curTurnScores.score:
            badDiff = sumWithFog - curTurnScores.score
            # isSerious = sumWithFog > curTurnScores.score + 4
            isSerious = True
            if isSerious and self.view_info:
                self.view_info.add_info_line(f'----FIX TM{team} sumWithFog {sumWithFog} > score {curTurnScores.score} (fog {currentCycleStats.approximate_fog_army_available_total}, city {currentCycleStats.approximate_fog_city_army})')
                self.view_info.add_info_line(f"----HIGH fixme, diff {badDiff}, sumArmy {sumArmy}")
            if currentCycleStats.approximate_fog_city_army < curTurnScores.cityCount:
                sumWithFog -= currentCycleStats.approximate_fog_city_army
                sumWithFog -= curTurnScores.cityCount
                currentCycleStats.approximate_fog_city_army = curTurnScores.cityCount
            else:
                # Tests/test_OpponentTracker.py::OpponentTrackerTests.test_should_conserve_full_fog_army_through_general_reveal:
                # when raw conservation says the hidden estimate is too high, do not blindly
                # manufacture negative gathered fog army. Consume any positive gathered estimate
                # first, then correct demonstrably over-attributed gather-queue excess (large
                # queued tiles can be lowered toward, but not below, their baseline 1s). Only
                # the residual after both corrections may still make the gathered pool negative.
                remainingBadDiff = badDiff

                positiveFogUsed = min(max(0, currentCycleStats.approximate_fog_army_available_total), remainingBadDiff)
                if positiveFogUsed > 0:
                    currentCycleStats.approximate_fog_army_available_total -= positiveFogUsed
                    sumWithFog -= positiveFogUsed
                    remainingBadDiff -= positiveFogUsed

                for player in currentCycleStats.players:
                    if remainingBadDiff <= 0:
                        break

                    gatherQueue = self.get_player_gather_queue(player)
                    queueReduction = gatherQueue.reduce_excess_by_lowering_largest_tiles(remainingBadDiff)
                    if queueReduction <= 0:
                        continue

                    sumArmy -= queueReduction
                    sumWithFog -= queueReduction
                    remainingBadDiff -= queueReduction

                if remainingBadDiff > 0:
                    currentCycleStats.approximate_fog_army_available_total -= remainingBadDiff
                    sumWithFog -= remainingBadDiff

            if isSerious and self.view_info:
                self.view_info.add_info_line(f'----FIXED sumWithFog {sumWithFog} score {curTurnScores.score} - fog {currentCycleStats.approximate_fog_army_available_total}, city {currentCycleStats.approximate_fog_city_army}')

    def send_general_distance_notification(self, maxDist: int, tile: Tile, generalConfidence: bool, emergingPlayer: int) -> None:
        """
        Notifies registered emergence listeners that `emergingPlayer` had an
        emergence event at `tile` that bounds their general position within
        `maxDist` distance of it.

        @param maxDist: max distance the emerging player's general could be from the tile.
        @param tile: the tile the emergence occurred at.
        @param generalConfidence: whether the bound is certain (team has no unknown cities).
        @param emergingPlayer: the attributed emerging player index (may differ from the tile's current owner, e.g. after captures or a general trade).
        """
        for notification in self.outbound_emergence_notifications:
            notification(maxDist, tile, generalConfidence, emergingPlayer)

    def get_team_unknown_city_count_by_player(self, player: int) -> int:
        """
        Gets the number of cities the players TEAM has that we have never had vision of yet (so basically the number of undiscovered obstacles that are cities).
        Excludes fog-guess cities.

        @param player:
        @return:
        """
        team = self.get_current_team_scores_by_player(player)
        unkCount = team.cityCount
        for pIdx in team.livingPlayers:
            p = self.map.players[pIdx]
            # general doesn't count
            unkCount -= 1
            for city in p.cities:
                if city.discovered and not city.isTempFogPrediction:
                    unkCount -= 1

        return unkCount

    def get_cycle_index(self, overrideTurn: int | None = None) -> int:
        """
        Returns the index of the current cycle (for things tracked cycle by cycle).

        @param overrideTurn:
        @return:
        """

        if overrideTurn is None:
            overrideTurn = self.map.turn

        return overrideTurn // 50

    def set_player_attack_timing(
            self,
            player: int,
            turn: int,
            distance: int,
            # emergence: int,
            efficiencyRatio: float,
            efficiencyRatioTrue: float
    ):
        cycleIndex = self.get_cycle_index(turn - 1)
        if player == -1:
            return

        cycleTurn = turn % 50

        team = self.map.players[player].team

        teamHistory = self.team_attack_cycle_timings[team]
        if cycleIndex >= len(teamHistory):
            raise AssertionError(f'p{player} tm{team} cycleIndex {cycleIndex} (turn {turn}) was oob teamHistory len{len(teamHistory)} (last {teamHistory[-1]})')

        thisCycleTiming = teamHistory[cycleIndex]
        turnWithDist = cycleTurn + distance

        if thisCycleTiming.actual_attack_cycle_turn < turnWithDist and efficiencyRatio >= thisCycleTiming.actual_efficiency:
            thisCycleTiming.actual_efficiency = efficiencyRatio
            thisCycleTiming.actual_true_efficiency = efficiencyRatioTrue
            thisCycleTiming.actual_attack_cycle_turn = turnWithDist

    def set_player_known_move_type(self, player: int, moveCategory: PlayerMoveCategory):
        self.last_player_move_type[player] = moveCategory

    def consume_fog_army_no_move(self, playerIndex: int, annihilatedArmy: int, allowConsumeGatherTile: bool = False, currentCycleStats: CycleStatsData | None = None):
        if currentCycleStats is None:
            currentCycleStats = self.get_current_cycle_stats_by_player(playerIndex)

        if not allowConsumeGatherTile or annihilatedArmy >= self._gather_queues_new_by_player[playerIndex].cur_max_tile_size:
            currentCycleStats.approximate_fog_army_available_total -= annihilatedArmy
            currentCycleStats.approximate_fog_army_available_total_true -= annihilatedArmy
            currentCycleStats.approximate_army_gathered_this_cycle -= annihilatedArmy
        else:
            removed = self._remove_queued_gather_closest_to_amount(playerIndex, annihilatedArmy + 1, leaveOne=True)
            if removed == -1:
                removed = 0
            currentCycleStats.approximate_fog_army_available_total -= annihilatedArmy - removed
            currentCycleStats.approximate_fog_army_available_total_true -= annihilatedArmy - removed
            currentCycleStats.approximate_army_gathered_this_cycle -= annihilatedArmy - removed

    def get_immediate_fog_risk(self, player: int, our_city_spanning_tree_tile_count: int) -> typing.Tuple[int, int, int, int]:
        """
        Calculates the immediate fog risk from a player against our territory.

        FogRisk = fog_army_suspected_gathered + total_fog_city_army - (numberOfCitiesTheyHave / 4 * our_city_spanning_tree_tile_count)

        @param player: The enemy player to calculate fog risk for
        @param our_city_spanning_tree_tile_count: Number of tiles in our city spanning tree (used to estimate their similar tree size)
        @return: Tuple of (total_fog_risk, fog_army_component, city_component, expected_city_spanning_offset)
        """
        stats = self.get_current_cycle_stats_by_player(player)
        if stats is None:
            return 0, 0, 0, 0

        enScores = self.get_current_team_scores_by_player(player)
        if enScores is None:
            return 0, 0, 0, 0

        # Fog army component: approximate fog army available
        fog_army_component = stats.approximate_fog_army_available_total

        # City component: total fog city army (all their cities, not limited)
        city_component = stats.approximate_fog_city_army

        # Calculate the expected city-based army offset based on their cities vs our spanning tree
        # This assumes their city spanning tree should be similar to ours in size
        cityLimit = self.estimate_fog_city_usage_count_by_cycle_behavior(player)
        self.get_next_fog_city_amounts(player, cityLimit)
        expected_city_spanning_offset = int(enScores.cityCount / 4 * our_city_spanning_tree_tile_count)

        total_fog_risk = fog_army_component + city_component - expected_city_spanning_offset

        return total_fog_risk, fog_army_component, city_component, expected_city_spanning_offset

    def estimate_fog_city_usage_count_by_cycle_behavior(self, player: int, inTurns: int = 0) -> int:
        """

        :param player:
        :param inTurns:
        :return: The number of cities that we expect the player could have consumed this round based on fog gather moves.
        """
        stats = self.get_current_cycle_stats_by_player(player)
        gatherMoveCount = max(stats.moves_spent_gathering_fog_tiles, stats.moves_spent_gathering_fog_tiles + inTurns)
        # UnitTests/test_OpponentTracker.py::OpponentTrackerAccountingUnitTests.test_should_not_count_retraversal_moves_as_new_city_gathering_capacity:
        # the same inferred fog moves are already used to account for land gathering. Only the
        # high-value portion of the deterministic gather cadence represents capacity to start
        # gathering additional cities; low-value retraversal moves mostly move existing stacks
        # through 2s/3s and must not make every city look fully gathered at each round rollover.
        effectiveCityGatherMoveCount = gatherMoveCount * FOG_CITY_HIGH_VALUE_MOVES_PER_RETRACE_CYCLE / FOG_CITY_RETRACE_CYCLE_LENGTH
        cityPotentialCount = round(effectiveCityGatherMoveCount / self.approximate_per_city_gather_distance)
        return max(0, min(stats.fog_city_count, cityPotentialCount))

    def get_fog_city_risk_in_turns_by_cycle_behavior(self, player, inTurns: int = 0, cityLimit: int = -1):
        if cityLimit == -1:
            cityLimit = self.estimate_fog_city_usage_count_by_cycle_behavior(player, inTurns)

        return self.get_next_fog_city_amounts(player, cityLimit=cityLimit)

    def estimate_city_contest_econ_value(self, asPlayer: int, enPlayer: int, armyReachingContestableCity: int) -> float:
        enemyTeamCityCount = self.get_current_team_scores_by_player(enPlayer).cityCount
        # They get a 2 city penalty (because our contested city is counting up, and they have one less city counting up) to their city econ rate
        cityContestedIncrementPenalty = 2
        cityContestBonus = armyReachingContestableCity / max(0.1, enemyTeamCityCount - cityContestedIncrementPenalty)

        return cityContestBonus
