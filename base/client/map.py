"""
    @ Harris Christiansen (Harris@HarrisChristiansen.com)
    January 2016
    Generals.io Automated Client - https://github.com/harrischristiansen/generals-bot
    Map: Objects for representing Generals IO Map and Tiles
"""
from __future__ import annotations

import itertools
import json
from copy import deepcopy
from dataclasses import dataclass
from base.client.tile import *

import logbook
import random
import typing
import uuid
from collections import deque

import BotLogging
from Interfaces import MapMatrixInterface, TileSet
MODIFIER_LEAPFROG = 0
MODIFIER_CITY_STATE = 1
MODIFIER_MISTY_VEIL = 2
MODIFIER_CRYSTAL_CLEAR = 3
MODIFIER_SILENT_WAR = 4
MODIFIER_DEFENSELESS = 5
MODIFIER_WATCHTOWER = 6
MODIFIER_TORUS = 7
MODIFIER_FADING_SMOG = 8
MODIFIER_DEFECTION = 9
MODIFIER_SLIPPERY = 10
MODIFIER_CHESS_CLOCK = 11

OBSERVATORY_RANGE = 7
LOOKOUT_RANGE = 2
WATCHTOWER_RANGE = 4

MAX_ALLY_SPAWN_DISTANCE = 10
MIN_ALLY_SPAWN_DISTANCE = 3

ENABLE_DEBUG_ASSERTS = False

LEFT_GAME_FFA_CAPTURE_LIMIT = 50
"""How many turns after an FFA player disconnects that you can capture their gen."""


_REPLAY_URLS = {
    'na': "http://generals.io/replays/",
    'eu': "http://eu.generals.io/replays/",
}

T = typing.TypeVar('T')


class TeamStats(object):
    __slots__ = (
        'tileCount',
        'score',
        'standingArmy',
        'cityCount',
        'fightingDiff',
        'unexplainedTileDelta',
        'teamId',
        'teamPlayers',
        'livingPlayers',
        'turn',
        'deserts',
    )

    def __init__(self, tileCount: int, score: int, standingArmy: int, cityCount: int, fightingDiff: int, unexplainedTileDelta: int, teamId: int, teamPlayers: typing.List[int], livingPlayers: typing.List[int], turn: int = 0, deserts: int = 0):
        self.tileCount: int = tileCount
        self.score: int = score
        self.standingArmy: int = standingArmy
        self.cityCount: int = cityCount
        """Including general"""
        self.fightingDiff: int = fightingDiff
        self.unexplainedTileDelta: int = unexplainedTileDelta
        self.teamId: int = teamId
        self.teamPlayers: typing.List[int] = teamPlayers
        self.livingPlayers: typing.List[int] = livingPlayers
        self.turn: int = turn
        self.deserts: int = deserts

    def __str__(self) -> str:
        return f'{self.score} {self.tileCount}t {self.cityCount}c  {self.standingArmy}standingArmy {self.fightingDiff}fightingDiff {self.unexplainedTileDelta}unexTileDelta, {self.deserts}des'


class Player(object):
    __slots__ = (
        'cities',
        'general',
        'index',
        'stars',
        'score',
        'team',
        'scoreDelta',
        'tileDelta',
        'unexplainedTileDelta',
        'tiles',
        'deserts',
        'desertCount',
        'lostSwamps',
        'swamps',
        'tileCount',
        'standingArmy',
        'visibleStandingArmy',
        'cityCount',
        'lastCityCount',
        'cityLostTurn',
        'cityGainedTurn',
        'delta25tiles',
        'delta25score',
        'actualScoreDelta',
        'expectedScoreDelta',
        'knownScoreDelta',
        'fighting_with_player',
        'last_move',
        'dead',
        'leftGame',
        'leftGameTurn',
        'capturedBy',
        'has_kill',
        'knowsKingLocation',
        'knowsAllyKingLocation',
        'aggression_factor',
        'last_seen_move_turn',
        'king_location_revealed_turn',
    )

    def __init__(self, player_index: int):
        self.cities: typing.List[Tile] = []
        self.general: Tile | None = None
        self.index: int = player_index
        self.stars = 0
        self.score: int = 0
        self.team: int = player_index

        self.scoreDelta: int = 0
        """The player score delta since last move."""

        self.tileDelta: int = 0
        """The player tile delta since last move."""

        self.unexplainedTileDelta: int = 0
        """The tile delta unexplained by known moves."""

        self.tiles: typing.List[Tile] = []
        self.deserts: typing.List[Tile] = []
        self.desertCount: int = 0

        self.lostSwamps: int = 0
        """Swamps this player owned that went to 0 army and went neutral this turn."""

        self.swamps: typing.List[Tile] = []
        self.tileCount: int = 0
        self.standingArmy: int = 0
        self.visibleStandingArmy: int = 0
        self.cityCount: int = 1
        self.lastCityCount: int = 1
        self.cityLostTurn: int = 0
        self.cityGainedTurn: int = 0
        self.delta25tiles: int = 0
        self.delta25score: int = 0
        self.actualScoreDelta: int = 0
        self.expectedScoreDelta: int = 0
        """The delta expected if no annihilations were to take place based on city counts and army bonuses"""
        self.knownScoreDelta: int = 0
        """The score delta that we understood including expected score delta and visible annihilations"""

        self.fighting_with_player: int = -1
        """
        If player score deltas show players fighting with each other on this turn, then this will be set.
        If multiple players are found that all match deltas, then tiebreaks are performed based on recent historical
        fights. If the player is clearly fighting with someone but the deltas dont line up because a third party is
        involved, then this value will be unmodified from previous turn, usually continuing to indicate the last player
        they were already fighting with.
        """

        self.last_move: typing.Tuple[Tile | None, Tile | None, bool] | None = None
        """Populated by the map based on tile and player deltas IF the map can determine FOR SURE what move the player made. (source, dest). One or the other may be null if one can be determined but the other can't."""

        self.dead = False
        """Set to true once a player is killed, or after they disconnect and the 50-turn-disconnect timer expires."""

        self.leftGame = False
        """True after a player has left the game."""

        self.leftGameTurn: int = -1
        """The turn the player left the game. Useful to know how many turns to attempt a capture are left."""

        self.capturedBy: int | None = None
        # Server-credited "has a kill" flag: True/False when the leaderboard payload carries it,
        # None when unknown (older payloads or SilentWar, which strips the field entirely).
        self.has_kill: bool | None = None
        self.knowsKingLocation: bool = False
        self.knowsAllyKingLocation: bool = False
        self.aggression_factor: float = 0
        """Hostility from enemy captures and provocation from our captures of their land."""
        self.last_seen_move_turn: int = 0
        """True if this player knows the map.player_index players general location. False otherwise."""
        self.king_location_revealed_turn: int = -1
        """The map turn this player's knowsKingLocation first flipped false->true via general
        adjacency in the bot's own scan (BotGeneralSafety episode trigger). -1 = never
        timestamped (old fixtures that load knowsKingLocation=True directly stay -1 and must
        not activate general-safety episodes)."""

    def __str__(self):
        return f'p{self.index}{" (dead)" if self.dead else ""}: tiles {self.tileCount}, cities {self.cityCount}, standingArmy {self.standingArmy}, general {str(self.general)}'


class Score(object):
    __slots__ = (
        'player',
        'total',
        'tiles',
        'dead',
        'has_kill',
    )

    def __init__(self, player: int, total: int, tiles: int, dead: bool, has_kill: bool | None = None):
        self.player: int = player
        self.total: int = total
        self.tiles: int = tiles
        self.dead: bool = dead
        # Authoritative server credited-kill flag; None preserves the unknown (absent) state.
        self.has_kill: bool | None = has_kill

    @staticmethod
    def from_server_scores(scores_from_server: typing.List[dict]):
        # scores_from_server is already re-ordered to player-index order by
        # _get_raw_scores_from_data (keyed on the server's 'i' field), so enumerate gives the
        # correct player identity even though leaderboardScores arrive sorted by standing.
        # 'has_kill' uses .get so a SilentWar payload that omits it stays None rather than False.
        return [
            Score(player, scores_entry['total'], scores_entry['tiles'], scores_entry['dead'],
                  scores_entry.get('has_kill'))
            for player, scores_entry
            in enumerate(scores_from_server)
        ]

    def __str__(self) -> str:
        return f'p{self.player}{" DEAD" if self.dead else ""} {self.total} {self.tiles}t'


@dataclass(slots=True)
class GeneralTrade(object):
    """
    A mutual general capture (general trade) detected on this map for the
    current turn: both players remain alive but exchanged generals and all
    non-general owned land at halved armies. Detected in MapBase.update from
    real tile deltas (a visible enemy isGeneral tile becoming ours while our
    old general goes fog or flips to the enemy; or, for an observing player,
    a living player whose visible land all flipped to a specific enemy while
    they stayed alive on the scoreboard) - never from a simulator or server
    notification.
    Tests: Tests/test_GeneralTrade.py
    """
    player: int
    """The player whose general was captured and who received the opponent's land (the local player when self-involved)."""
    opponent: int
    """The other player in the trade."""
    old_general: Tile | None
    """The tile that was `player`'s general and is now `opponent`'s general."""
    new_general: Tile | None
    """The tile that was `opponent`'s general and is now `player`'s general."""
    turn: int = -1
    """The map turn the trade took effect on (server event turn T applied at T+1)."""


@dataclass(slots=True)
class GeneralTradeNotification(object):
    """
    A parsed server general_trade system message (Game.js
    buildGeneralTradeMessage): the pair usernames are resolved to player
    indices at parse time via map.usernames. SilentWar anonymous events carry
    no pair (player_a/player_b are None).
    Tests: Tests/test_FfaGeneralTrade.py
    """
    server_turn: int
    """The server turn the event was emitted on (the swap applies at server_turn + 1)."""
    player_a: int | None
    """One traded player's index, or None for anonymous events."""
    player_b: int | None
    """The other traded player's index, or None for anonymous events."""


class DistanceMapper:
    resets_total: int = 0
    """Generation counter bumped by recalculate() - consumers keying caches on
    pathability/distance-map generations compare against this."""

    def get_distance_between_or_none(self, tileA: Tile, tileB: Tile) -> int | None:
        raise NotImplementedError()

    def get_distance_between(self, tileA: Tile, tileB: Tile) -> int:
        raise NotImplementedError()

    def get_distance_between_or_none_dual_cache(self, tileA: Tile, tileB: Tile) -> int | None:
        raise NotImplementedError()

    def get_distance_between_dual_cache(self, tileA: Tile, tileB: Tile) -> int:
        raise NotImplementedError()

    def get_tile_dist_matrix(self, tile: Tile) -> MapMatrixInterface[int]:
        """Actually returns mapmatrix, but they behave similarly and cant declare mapmatrix here because it uses map as a circular reference."""
        raise NotImplementedError()

    def recalculate(self):
        """Wipe all cached distances."""
        raise NotImplementedError()

    def dump_times(self):
        raise NotImplementedError()

    def reset_times(self):
        raise NotImplementedError()


# UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_threshold_option_semantics_and_relaxation - match JavaScript's `value || 0.5` default for absent and zero options.
def normalize_spawn_fairness_option(value: float | None) -> float:
    """Apply the server's default semantics to a spawn-fairness option."""
    if value is None or value == 0.0:
        return 0.5
    return value


class MapBase(object):
    DO_NOT_RANDOMIZE: bool = False
    """Static property to prevent randomizing the tile adjacency matrix."""

    def __init__(self,
                 player_index: int,
                 teams: typing.Union[None, typing.List[int]],  # the players index into this array gives the index of their teammate as the value.
                 user_names: typing.List[str],
                 turn: int,
                 map_grid_y_x: typing.List[typing.List[Tile]],  # dont need to init movable and stuff
                 replay_url: str,
                 replay_id: typing.Union[None, str] = None,
                 modifiers: typing.List[int] | None = None
                 ):
        # Start Data
        self.remainingCycleTurns: int = 0
        self.cycleTurn: int = 0
        self.distance_mapper: DistanceMapper = DistanceMapper()
        self.last_player_index_submitted_move: typing.Tuple[Tile, Tile, bool] | None = None
        self._player_index_by_color: dict[int, int] = {}
        self.player_index: int = player_index  # Integer Player Index
        # TODO TEAMMATE
        self.is_2v2: bool = False
        self.teammates: typing.Set[int] = set()
        self.lookouts: typing.Set[Tile] = set()
        self.observatories: typing.Set[Tile] = set()
        self.swamps: typing.Set[Tile] = set()
        self.deserts: typing.Set[Tile] = set()
        self.modifiers_by_id = [False for i in range(30)]
        self.is_custom_map: bool = False
        self.spawn_fairness_option: float = 0.5
        self.use_basic_city_counter = False
        if modifiers:
            for m in modifiers:
                self.modifiers_by_id[m] = True

        self.has_leapfrog = self.modifiers_by_id[MODIFIER_LEAPFROG]
        self.has_city_state = self.modifiers_by_id[MODIFIER_CITY_STATE]
        self.has_misty_veil = self.modifiers_by_id[MODIFIER_MISTY_VEIL]
        self.has_crystal_clear = self.modifiers_by_id[MODIFIER_CRYSTAL_CLEAR]
        self.has_silent_war = self.modifiers_by_id[MODIFIER_SILENT_WAR]
        self.has_defenseless = self.modifiers_by_id[MODIFIER_DEFENSELESS]
        self.has_watchtower = self.modifiers_by_id[MODIFIER_WATCHTOWER]
        self.has_torus = self.modifiers_by_id[MODIFIER_TORUS]
        self.has_fading_smog = self.modifiers_by_id[MODIFIER_FADING_SMOG]
        self.has_defection = self.modifiers_by_id[MODIFIER_DEFECTION]
        self.has_slippery = self.modifiers_by_id[MODIFIER_SLIPPERY]

        self.chess_clock_normal: bool = False
        self.chess_clock_unlimited: bool = False

        self.is_low_cost_city_game: bool = False
        self.is_walled_city_game: bool = False
        self.walled_city_base_value: int | None = None

        self.valid_spawns: typing.Set[Tile] | None = None
        """When custom maps have pre-defined spawn locations."""

        self.usernames: typing.List[str] = user_names  # List of String Usernames
        self.players: typing.List[Player] = [Player(x) for x in range(len(self.usernames))]

        self.unique_teams: typing.List[int] = [p.index for p in self.players]
        """Array of the team ids that are in the game."""

        self.teams: typing.List[int] | None = None
        self.team_ids_by_player_index: typing.List[int] = []
        self._teammates_by_player: typing.List[typing.List[int]] = []
        self._teammates_by_player_no_self: typing.List[typing.List[int]] = []
        self._teammates_by_team: typing.List[typing.List[int]] = []
        self._team_stats: typing.List[TeamStats | None] = []
        self.friendly_team: int = 0
        self.set_teams(teams)

        self._pending_trade_notifications: typing.List[GeneralTradeNotification] = []
        """Server general_trade messages queued to apply on their effect turn's update."""
        self._applied_trade_keys: typing.Set[typing.Tuple[int, int, int]] = set()
        """(effectTurn, loPlayer, hiPlayer) dedup keys for already-applied trades."""
        self._pre_trade_generals: typing.List[Tile | None] = []
        """Previous-turn generals refs snapshotted BEFORE raw tile updates, for original-identity swaps."""
        self._pre_trade_city_counts: typing.List[int] = []
        """Previous-turn city estimates, before raw update callbacks alter their owners."""
        self._anonymous_trade_turns: typing.Set[int] = set()
        """Server turns of anonymous (SilentWar) trade events, retained for dedup/record."""
        self._self_trade_notification_opponent: int = -1
        """Opponent hint from a server notification when the trade involves the local player."""
        self._orphanedGeneralCandidates: typing.Set[Tile] = set()
        """Generals-slot evictees whose isGeneral flags may be stale fog pins; cleared
        at the end of update() once trade repair has rebound any real swapped gens."""

        self.pathable_tiles: typing.Set[Tile] = set()
        """Tiles PATHABLE from the general spawn on the map, including neutral cities but not including mountains/undiscovered obstacles"""

        self._passability_fingerprint: typing.Tuple[int, ...] | None = ()
        """Tile indexes of every isObstacle tile, snapshotted at the end of each
        update_reachable. The distance-matrix BFS consumes exactly movable+isObstacle,
        so any flip anywhere invalidates the cached matrices - unlike the old
        len(pathable_tiles) proxy, which was blind to flips outside the generals'
        reachable flood (live ffa 6MUtL8Xax t409-420: fog-converted TILE_OBSTACLE
        predictions deep in fog never changed the count, stale matrices crashed
        LoopDetector._walk_downhill every turn). None marks a mid-turn fog reset
        whose obstacle layout can change again before the next snapshot."""

        self.reachable_tiles: typing.Set[Tile] = set()
        """
        Tiles REACHABLE from the general spawn on the map, this includes EVERYTHING from pathableTiles but ALSO
        includes mountains and undiscovered obstacles that are left/right/up/down adjacent to anything in pathableTiles
        """

        self.visible_tiles: typing.Set[Tile] = set()
        """All tiles that are currently visible on the map, as a set."""

        self.notify_tile_captures = []
        self.notify_tile_deltas = []
        self.notify_city_found = []
        self.notify_tile_discovered = []
        self.notify_tile_vision_changed = []
        self.notify_general_revealed = []
        self.notify_player_captures = []

        # First Game Data
        # self._applyUpdateDiff(data)
        self.rows: int = len(map_grid_y_x)  # Integer Number Grid Rows
        self.cols: int = len(map_grid_y_x[0])  # Integer Number Grid Cols
        self.grid: typing.List[typing.List[Tile]] = map_grid_y_x
        self.army_moved_grid: typing.List[typing.List[bool]] = []
        self.army_emergences: typing.Dict[Tile, typing.Tuple[int, int]] = {}
        """Lookup from Tile to (emergedAmount, emergingPlayer)"""

        self.is_city_bonus_turn: bool = turn & 1 == 0
        self.is_army_bonus_turn: bool = turn % 50 == 0

        self._turn: int = turn  # Integer Turn # (1 turn / 0.5 seconds)

        # List of 8 Generals (None if not found)
        self.generals: typing.List[typing.Union[Tile, None]] = [
            None
            for x
            in range(16)]

        self.tiles_by_index: typing.List[Tile] = [None] * self.rows * self.cols
        for r in map_grid_y_x:
            for tile in r:
                self.tiles_by_index[tile.tile_index] = tile

        self.init_grid_movable()

        # List of City Tiles. Need concept of hidden cities from sim..? or maintain two maps, maybe. one the sim maintains perfect knowledge of, and one for each bot with imperfect knowledge from the sim.
        self.replay_url = replay_url
        self.replay_id = replay_id
        if self.replay_id is None:
            self.replay_id = f'TEST__{str(uuid.uuid4())}'

        self.scores: typing.List[Score] = [Score(x, 0, 0, False) for x in range(16)]  # List of Player Scores

        self.complete: bool = False
        """Game Complete"""

        self.result: bool = False
        """Game Result (True = Won)"""

        self.scoreHistory: typing.List[typing.List[Score] | None] = [None for i in range(50)]
        """Last 50 turns worth of score histories, by player."""

        self.remainingPlayers = 0

        self.resume_data: typing.Dict[str, str] = {}
        """Data for resuming a game in unit test. Unused in normal games."""
        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_legacy_resume_without_island_ids_disables_fairness - distinguish empty txtmaps from live spawn-in maps.
        self.resume_data_is_txtmap: bool = False

        self.unexplained_deltas = {}
        self.moved_here_set = set()

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
        # tiles bulk-transferred to a capturer by handle_player_capture before this turn's diff is
        # applied, and the capturers themselves. Consumed (and cleared) by
        # detect_movement_and_populate_unexplained_diffs, which zeroes their
        # halving/prediction deltas so they are not reconstructed as fake
        # moves/emergences, the same way _normalize_general_trade_deltas handles mutual trades.
        # Fog tiles we mispredicted as neutral/other-owned are never repaired, so the
        # capturers set catches their gainedSight + owner-flip signature as a fallback.
        self._capture_transfer_tiles: typing.Set[Tile] = set()
        self._player_capturers_since_last_update: typing.Set[int] = set()

    def __repr__(self):
        return str(self)

    def __str__(self):
        return f'p{self.player_index} t{self.turn}'

    @property
    def turn(self) -> int:
        return self._turn

    @turn.setter
    def turn(self, val: int):
        self.cycleTurn = val % 50
        self.remainingCycleTurns = 50 - self.cycleTurn

        if val & 1 == 0:
            self.is_city_bonus_turn = True
            self.is_army_bonus_turn = self.cycleTurn == 0
        else:
            self.is_army_bonus_turn = False
            self.is_city_bonus_turn = False

        self._turn = val

    @property
    def is_chess_clock(self) -> bool:
        """True if the game is in either Chess Clock mode (normal or unlimited)."""
        return self.chess_clock_normal or self.chess_clock_unlimited

    def __getstate__(self):
        state = self.__dict__.copy()

        state.pop('notify_tile_captures', None)
        state.pop('notify_tile_deltas', None)
        state.pop('notify_city_found', None)
        state.pop('notify_tile_discovered', None)
        state.pop('notify_tile_vision_changed', None)
        state.pop('notify_general_revealed', None)
        state.pop('notify_player_captures', None)
        oldDistMapper = state.pop('distance_mapper', None)
        state.pop('resume_data', None)

        if isinstance(self.pathable_tiles, set):
            state['pathable_tiles'] = [t.tile_index for t in state['pathable_tiles']]
            # state['reachable_tiles'] = [t.tile_index for t in state['pathable_tiles']]
            # state['visible_tiles'] = [t.tile_index for t in state['pathable_tiles']]
            # state.pop('pathable_tiles', None)
            state.pop('reachable_tiles', None)
            state.pop('visible_tiles', None)
        state.pop('grid', None)
        state.pop('_passability_fingerprint', None)
        state.pop('unexplained_deltas', None)
        state.pop('moved_here_set', None)
        state.pop('army_moved_grid', None)
        state.pop('_capture_transfer_tiles', None)
        state.pop('_player_capturers_since_last_update', None)
        state.pop('_orphanedGeneralCandidates', None)

        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        # serialized maps saved before the trade-notification fields existed
        # lack them; rehydrate explicit defaults (never hasattr checks)
        self.__dict__.setdefault('general_trades', [])
        self.__dict__.setdefault('_pending_trade_notifications', [])
        self.__dict__.setdefault('_applied_trade_keys', set())
        self.__dict__.setdefault('_pre_trade_generals', [])
        self.__dict__.setdefault('_pre_trade_city_counts', [])
        self.__dict__.setdefault('_anonymous_trade_turns', set())
        self.__dict__.setdefault('_self_trade_notification_opponent', -1)
        self.__dict__.setdefault('_capture_transfer_tiles', set())
        self.__dict__.setdefault('_player_capturers_since_last_update', set())
        self.__dict__.setdefault('_orphanedGeneralCandidates', set())
        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_legacy_resume_without_island_ids_disables_fairness - old pickled maps need an explicit empty resume-data state.
        self.__dict__.setdefault('resume_data', {})
        self.__dict__.setdefault('resume_data_is_txtmap', False)
        # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_spawn_fairness_option_txtmap_round_trip - legacy pickled maps predate the typed spawn option.
        self.__dict__.setdefault('spawn_fairness_option', 0.5)
        # legacy pickled maps predate the passability fingerprint; empty tuple forces
        # one benign recalculate on the first post-resume update_reachable.
        self.__dict__.setdefault('_passability_fingerprint', ())
        self.notify_tile_captures = []
        self.notify_tile_deltas = []
        self.notify_city_found = []
        self.notify_tile_discovered = []
        self.notify_tile_vision_changed = []
        self.notify_general_revealed = []
        self.notify_player_captures = []

        # tiles by index is the only list of tiles included in state.
        self.grid = [[None for x in range(self.cols)] for y in range(self.rows)]
        for tile in self.tiles_by_index:
            self.grid[tile.y][tile.x] = tile

        self.pathable_tiles = {self.tiles_by_index[i] for i in self.pathable_tiles}

        for tile in self.tiles_by_index:
            tile.movable = [self.tiles_by_index[i] for i in tile.movable]
            tile.adjacents = [self.tiles_by_index[i] for i in tile.adjacents]
            tile.visibleTo = [self.tiles_by_index[i] for i in tile.visibleTo]

    """
    vvv
Beginning: calculating general danger / threats (0.0711 in)
[2024-09-01 17:46:08.952167] INFO: Generic: ------  fastest threat analyzer: depth 16
Traceback (most recent call last):
  File "D:/2019_reformat_Backup/generals-bot/base/viewer.py", line 415, in run_main_viewer_loop
    self._drawGrid()
  File "D:/2019_reformat_Backup/generals-bot/base/viewer.py", line 526, in _drawGrid
    tile = self._map.grid[row][column]
           ^^^^^^^^^^^^^^
AttributeError: 'Map' object has no attribute 'grid'

[2024-09-01 17:46:08.952167] INFO: Generic: DEST BFS FOUND KILLPATH OF LENGTH 1 VALUE 112
[112a 1t] 20,18 -> 21,18
[2024-09-01 17:46:08.952167] INFO: Generic: saveTile blocks path to our king: 20,18
[2024-09-01 17:46:08.953167] INFO: Generic: dest BFS found KILL against
    """
    def get_all_tiles(self) -> typing.Generator[Tile, None, None]:
        for t in self.tiles_by_index:
            yield t

    def get_all_tiles_for_team_of_player(self, player: int) -> typing.Generator[Tile, None, None]:
        for p in self._teammates_by_player[player]:
            playerObj = self.players[p]

            for tile in playerObj.tiles:
                yield tile

    def get_all_tiles_for_team(self, teamId: int) -> typing.Generator[Tile, None, None]:
        for p in self._teammates_by_team[teamId]:
            playerObj = self.players[p]

            for tile in playerObj.tiles:
                yield tile

    def manhattan_dist(self, tileA: Tile, tileB: Tile) -> int:
        if self.has_torus:
            xMin = min(abs(tileA.x - tileB.x), abs(tileA.x - tileB.x + self.cols), abs(tileB.x - tileA.x + self.cols))
            yMin = min(abs(tileA.y - tileB.y), abs(tileA.y - tileB.y + self.rows), abs(tileB.y - tileA.y + self.rows))

            return xMin + yMin
        return abs(tileA.x - tileB.x) + abs(tileA.y - tileB.y)

    def euclidDist(self, x: float, y: float, x2: float, y2: float) -> float:
        bestX = x
        bestY = y

        if self.has_torus:
            stdX = abs(x - x2)
            best = stdX
            xPlus = abs(x - x2 + self.cols)
            if xPlus < best:
                best = xPlus
                bestX = x + self.cols

            xMinus = abs(x2 - x + self.cols)
            if xMinus < best:
                best = xMinus
                bestX = x - self.cols

            stdY = abs(y - y2)
            best = stdY
            yPlus = abs(y - y2 + self.cols)
            if yPlus < best:
                best = yPlus
                bestY = y + self.cols

            yMinus = abs(y2 - y + self.cols)
            if yMinus < best:
                best = yMinus
                bestY = y - self.cols

        if bestX == x2 and bestY == y2:
            return 0

        return pow(pow(abs(bestX - x2), 2) + pow(abs(bestY - y2), 2), 0.5)

    def euclidDistExp(self, x: float, y: float, x2: float, y2: float) -> float:
        """Euclid distance, but no square roots. Only valid for comparison, do not use as actual distances. Faster than map.euclidDist (due to no square root)"""
        bestX = x
        bestY = y

        if self.has_torus:
            stdX = abs(x - x2)
            best = stdX
            xPlus = abs(x - x2 + self.cols)
            if xPlus < best:
                best = xPlus
                bestX = x + self.cols

            xMinus = abs(x2 - x + self.cols)
            if xMinus < best:
                best = xMinus
                bestX = x - self.cols

            stdY = abs(y - y2)
            best = stdY
            yPlus = abs(y - y2 + self.cols)
            if yPlus < best:
                best = yPlus
                bestY = y + self.cols

            yMinus = abs(y2 - y + self.cols)
            if yMinus < best:
                best = yMinus
                bestY = y - self.cols

        if bestX == x2 and bestY == y2:
            return 0

        return pow(abs(bestX - x2), 2) + pow(abs(bestY - y2), 2)

    def euclidDistTile(self, a: Tile, b: Tile) -> float:
        return self.euclidDist(a.x, a.y, b.x, b.y)

    def GetTile(self, x, y) -> Tile | None:
        if x < 0 or x >= self.cols or y < 0 or y >= self.rows:
            return None
        return self.grid[y][x]

    def At(self, x, y) -> Tile:
        return self.grid[y][x]

    def GetTileModifierSafe(self, x, y) -> Tile | None:
        if self.has_torus:
            return self.GetTileTorus(x, y)

        return self.GetTile(x, y)

    def GetTileTorus(self, x, y) -> Tile:
        while x < 0:
            x += self.cols
        while x >= self.cols:
            x -= self.cols
        while y < 0:
            y += self.rows
        while y >= self.rows:
            y -= self.rows

        return self.grid[y][x]

    def _update_player_information(self, bypassDeltas: bool):
        cityCounts = [0 for i in range(len(self.players))]
        for player in self.players:
            if self.scores[player.index] is None:
                continue
            # print("player {}".format(player.index))
            player.scoreDelta = self.scores[player.index].total - player.score
            player.score = self.scores[player.index].total
            player.tileDelta = self.scores[player.index].tiles - player.tileCount
            player.unexplainedTileDelta = player.tileDelta
            player.tileCount = self.scores[player.index].tiles
            player.standingArmy = self.scores[player.index].total - self.scores[player.index].tiles
            # Authoritative credited-kill is three-valued: only a known server value overwrites the
            # player, so a SilentWar payload that omits has_kill preserves the previously known credit.
            if self.scores[player.index].has_kill is not None:
                player.has_kill = self.scores[player.index].has_kill

        last = self.scoreHistory[len(self.scoreHistory) - 1]
        earliest = last
        for i in range(len(self.scoreHistory) - 2, 0, -1):
            priorTurn = self.turn - i
            # logbook.info(f'DUMB cityCount i {i} turn {priorTurn}')
            scores = self.scoreHistory[i]
            # print("turn {}".format(turn))
            if earliest is None:
                earliest = scores
            if last is not None:
                for p, player in enumerate(self.players):
                    score = scores[p]
                    lastScore = last[p]
                    tileDelta = score.tiles - lastScore.tiles
                    # Tests/test_FfaGeneralTrade.py::test_map__ffa_trade__city_estimates:
                    # score observations from before/at a player's trade
                    # describe the OLD territory's production, so they cannot
                    # infer the current city's production at all.
                    if any(priorTurn <= turn and p in (pA, pB) for turn, pA, pB in self._applied_trade_keys):
                        continue

                    # print("player {} delta {}".format(player.index, delta))
                    if abs(tileDelta) <= 1 and not priorTurn % 50 == 0:  # ignore army bonus turns and other player captures
                        delta = score.total - lastScore.total
                        if delta > 0 and delta > cityCounts[p]:
                            # logbook.info(f'player {p} delta {delta} is new DUMB city count? score.total {score.total} lastScore.total {lastScore.total} turn {priorTurn}')
                            cityCounts[p] = delta
            last = scores
        self.remainingPlayers = 0
        for i, player in enumerate(self.players):
            if not player.dead:
                if earliest is not None:
                    player.delta25score = self.players[i].score - earliest[i].total
                    player.delta25tiles = self.players[i].tileCount - earliest[i].tiles
                if self.scores[i].dead:
                    # wait one turn upon receiving a 'dead' update to allow for 'capture' messages that are arriving late.
                    if not player.leftGame:  # this
                        player.leftGame = True
                        player.leftGameTurn = self.turn

                        logbook.info(f'WARNING, setting dead player p{player.index} surrendered but hasnt left')
                    else:
                        logbook.info(f'WARNING, ok player left the game now, we can convert their stuff p{player.index} surrendered but hasnt left')
                        # don't immediately set 'dead' so that we keep attacking disconnected player
                        if self.scores[i].tiles == 0:
                            player.dead = True
                            if len(player.tiles) > 0:
                                for tile in player.tiles:
                                    if not tile.visible:
                                        tile.set_disconnected_neutral()
                            if player.general is not None and player.general.isGeneral:
                                logbook.warning(f'WARNING, GENERAL WAS NOT RESET TO CITY ON DEAD PLAYER BY THE TIME WE WERE CALCULATING SCORES, THE FUCK? {player.general}')
                                player.general.isGeneral = False
                                player.general.isCity = True

                            if self.generals[player.index] is not None:
                                logbook.info(f'WARNING, setting forfeited player p{player.index} general {self.generals[player.index]} = None')
                                self.generals[player.index] = None

                else:
                    self.remainingPlayers += 1

        self.use_basic_city_counter = True
        if (self.remainingPlayers == 2 or self.is_2v2) and (len(self.deserts) == 0 or not self.is_army_bonus_turn):  #  and len(self.swamps) == 0
            self.use_basic_city_counter = False
        logbook.info(f'CITY_COUNT turn {self.turn}: use_basic_city_counter {self.use_basic_city_counter} for this turn...')

        if not bypassDeltas:
            self.calculate_player_deltas()

        if self.use_basic_city_counter:
            for i, player in enumerate(self.players):
                if not player.dead and player.index != self.player_index and player.index not in self.teammates:
                    if player.cityCount < cityCounts[i]:
                        player.cityGainedTurn = self.turn
                    elif player.cityCount > cityCounts[i]:
                        player.cityLostTurn = self.turn
                    if cityCounts[i] > 0:
                        logbook.info(f'CITY_COUNT DUMB setting player{i} cities from {player.cityCount} to {cityCounts[i]}')
                        player.cityCount = cityCounts[i]

    def handle_player_capture_text(self, text):
        capturer, capturee = text.split(" captured ")
        capturee = capturee[:-1]

        capturerIdx = self.get_id_from_username(capturer)
        captureeIdx = self.get_id_from_username(capturee)

        self.handle_player_capture(capturerIdx, captureeIdx)

    def handle_player_capture(self, capturerIdx: int, captureeIdx: int):
        if captureeIdx == self.player_index:
            logbook.info(
                f"\n\n    ~~~~~~~~~\nWE WERE CAPTURED BY {self.usernames[capturerIdx]}, IGNORING CAPTURE: {self.usernames[captureeIdx]} ({captureeIdx}) by {self.usernames[capturerIdx]} ({capturerIdx})\n    ~~~~~~~~~\n")
            return

        if self.player_index == capturerIdx or capturerIdx in self.teammates:
            logbook.info(
                f"\n\n    ~~~~~~~~~\nWE CAPTURED {captureeIdx}, NUKING UNDISCOVEREDS: {self.usernames[captureeIdx]} ({captureeIdx}) by {self.usernames[capturerIdx]} ({capturerIdx})\n    ~~~~~~~~~\n")
            for tile in self.get_all_tiles():
                if tile.player == captureeIdx and not tile.visible:
                    self.reset_wrong_undiscovered_fog_guess(tile)

        logbook.info(
            f"\n\n    ~~~~~~~~~\nPlayer captured: {self.usernames[captureeIdx]} ({captureeIdx}) by {self.usernames[capturerIdx]} ({capturerIdx})\n    ~~~~~~~~~\n")

        if captureeIdx < 0:
            raise AssertionError(f'what? Player captured was {captureeIdx}')

        for handler in self.notify_player_captures:
            handler(captureeIdx, capturerIdx)

        capturedGen = self.generals[captureeIdx]
        if capturedGen is None:
            capturedGen = self.players[captureeIdx].general
        if capturedGen is not None:
            capturedGen.isGeneral = False
            capturedGen.isCity = True
            for eventHandler in self.notify_city_found:
                eventHandler(capturedGen)
        if captureeIdx == self.player_index:
            logbook.error(f'YO WTF WHY DO WE HAVE OURSELVES AS CAPTUREE??')
        else:
            self.generals[captureeIdx] = None
            # TEMPORARY DIAGNOSTIC (general-coloring investigation): generals[capturee] is
            # cleared but players[capturee].general may still point at the transferred tile
            stalePGen = self.players[captureeIdx].general
            if stalePGen is not None:
                logbook.error(
                    f'GENDIAG p{captureeIdx} captured by p{capturerIdx}: players[].general left dangling on '
                    f'{stalePGen} (own={stalePGen.player},G={stalePGen.isGeneral}) while generals[{captureeIdx}]=None')
            self.players[captureeIdx].general = None

        capturingPlayer = self.players[capturerIdx]
        captureePlayer = self.players[captureeIdx]
        captureePlayer.capturedBy = capturerIdx
        self._player_capturers_since_last_update.add(capturerIdx)
        logbook.info(f'CITY_COUNT increasing capturer p{capturerIdx} cities from {capturingPlayer.cityCount} by captured players {captureePlayer.cityCount} cityCount')
        capturingPlayer.cityCount += captureePlayer.cityCount
        for tile in self.get_all_tiles():
            if tile.player != captureeIdx:
                continue

            if not tile.discovered:
                # if tile.isCity:
                self.reset_wrong_undiscovered_fog_guess(tile)
                #
                # tile.army = 0
                # tile.tile = TILE_FOG
                # tile.player = -1
                # tile.isGeneral = False
                continue

            tile.discoveredAsNeutral = True
            # DONT use this, this sets deltas :s
            # tile.update(self, tile.tile, tile.army // 2, overridePlayer=capturerIdx)
            wasGeneral = tile.isGeneral
            tile.isGeneral = False
            tile.tile = capturerIdx
            tile.player = capturerIdx
            if wasGeneral:
                tile.isCity = True

                for eventHandler in self.notify_city_found:
                    eventHandler(tile)
            else:
                tile.army = tile.army - tile.army // 2

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
            # record the tile as part of this capture's bulk transfer so
            # detect_movement_and_populate_unexplained_diffs zeroes its halving delta
            # instead of treating it as an emergence/fake move.
            self._capture_transfer_tiles.add(tile)

            for eventHandler in self.notify_tile_deltas:
                eventHandler(tile)

            if tile.isCity and tile not in capturingPlayer.cities:
                capturingPlayer.cities.append(tile)
                # already covered by the capturing/capturee update above...
                # capturingPlayer.cityCount += 1

            for eventHandler in self.notify_tile_captures:
                eventHandler(tile)

    def get_id_from_username(self, username):
        for i, curName in enumerate(self.usernames):
            if username == curName:
                return i
        for i, curName in enumerate(self.usernames):
            if BotLogging.get_file_safe_username(username) == BotLogging.get_file_safe_username(curName):
                return i

        return -1

    def update_turn(self, turn: int):
        self.turn = turn
        # Tests: Tests/test_FfaGeneralTrade.py - raw tile updates rewrite and
        # even CLEAR self.generals entries; snapshot the previous-turn
        # references first so general trades can swap the ORIGINAL known
        # general identities instead of already-overwritten refs.
        self._pre_trade_generals = list(self.generals)
        self._pre_trade_city_counts = [player.cityCount for player in self.players]
        self._self_trade_notification_opponent = -1
        self._anonymous_trade_turns = {turn for turn in self._anonymous_trade_turns if turn >= self.turn - 100}
        self.clear_deltas()
        # reset each turn; repopulated by pending trade notifications and
        # _detect_and_repair_general_trade inside update().
        self.general_trade: GeneralTrade | None = None
        self.general_trades: typing.List[GeneralTrade] = []

    def handle_general_trade_message(self, message: typing.Dict[str, object]) -> None:
        """
        Parses a server general_trade system message into a typed
        GeneralTradeNotification and queues it to apply at the map update for
        server_turn + 1 (the event is emitted during server execution of turn
        T and arrives with the T+1 game_update). Anonymous (SilentWar)
        payloads carry no pair - the event turn is recorded for the dedup
        record but never resolves a pair on its own.

        Malformed server data (missing/wrong turn, non-distinct or unknown
        pair names) raises ValueError rather than silently guessing.

        Tests: Tests/test_FfaGeneralTrade.py
        """
        if message.get('eventType') != 'general_trade':
            raise ValueError(f'handle_general_trade_message received non-trade payload {message}')
        if 'username' in message:
            raise ValueError(f'general_trade message carried a user sender - forged chat is not a server event {message}')
        rawTurn = message.get('turn')
        # bool is an int subclass - reject it explicitly as a malformed turn
        if not isinstance(rawTurn, int) or isinstance(rawTurn, bool) or rawTurn < 0:
            raise ValueError(f'general_trade message has invalid turn {rawTurn!r}')
        serverTurn = rawTurn
        playerA: int | None = None
        playerB: int | None = None
        multiText = message.get('multiText')
        if multiText is not None and not (isinstance(multiText, list) and len(multiText) >= 3):
            # a PRESENT but malformed multiText is bad server data, not an
            # anonymous (SilentWar) payload - raise rather than guess
            raise ValueError(f'general_trade message has malformed multiText {multiText!r}')
        if isinstance(multiText, list) and len(multiText) >= 3:
            # exact usernames.index lookups - the file-safe fallback in
            # get_id_from_username can collide on punctuation-variant names
            try:
                idxA = self.usernames.index(str(multiText[0]))
                idxB = self.usernames.index(str(multiText[2]))
            except ValueError:
                raise ValueError(f'general_trade message references unknown player names {multiText}')
            if idxA == idxB:
                raise ValueError(f'general_trade message has non-distinct pair {multiText}')
            playerA, playerB = idxA, idxB
        else:
            # anonymous (SilentWar): record the event turn only - it never
            # resolves a pair and never invalidates models on its own
            self._anonymous_trade_turns.add(serverTurn)
            return
        notification = GeneralTradeNotification(server_turn=serverTurn, player_a=playerA, player_b=playerB)
        self._pending_trade_notifications.append(notification)

    def _trade_key(self, turn: int, pA: int, pB: int) -> typing.Tuple[int, int, int]:
        """Dedup key for a trade event: (effect turn, lo pair, hi pair)."""
        return (turn, min(pA, pB), max(pA, pB))

    def _queue_trade_event(self, trade: GeneralTrade) -> bool:
        """Registers a resolved GeneralTrade for this update, deduplicated by
        (turn, pair); returns True if newly recorded."""
        key = self._trade_key(trade.turn, trade.player, trade.opponent)
        if key in self._applied_trade_keys:
            return False
        self._applied_trade_keys.add(key)
        # compatibility: general_trade prefers the self-involving pair so old
        # self-trade handlers keep working in multi-pair turns
        if self.general_trade is None or trade.player == self.player_index or trade.opponent == self.player_index:
            self.general_trade = trade
        self.general_trades.append(trade)
        return True

    @property
    def traded_players_this_turn(self) -> typing.Set[int]:
        """Union of every player index involved in ANY recorded trade this
        turn (all entries of general_trades, not just the compat first)."""
        result: typing.Set[int] = set()
        for trade in self.general_trades:
            result.add(trade.player)
            result.add(trade.opponent)
        return result

    def update_scores(self, scores: typing.List[Score]):
        """ONLY call this when simulating the game"""
        self.scores = scores

    def get_team_stats_by_team_id(self, teamId: int) -> TeamStats:
        curStats = self._team_stats[teamId]

        if teamId == -1 and curStats is not None:
            curStats.turn = self.turn
            return curStats

        if curStats is None or curStats.turn != self.turn:
            for curTeamId in self.team_ids_by_player_index:
                tileCount = 0
                score = 0
                standingArmy = 0
                cities = 0
                deserts = 0
                fightingDiff = 0
                unexplainedTileDelta = 0
                teamPlayers = self._teammates_by_team[curTeamId]
                for pIdx in teamPlayers:
                    player = self.players[pIdx]

                    tileCount += player.tileCount
                    score += player.score
                    standingArmy += player.standingArmy
                    cities += player.cityCount
                    # TODO get actual desert count with fancy calculations, perhaps...?
                    deserts += len(player.deserts)
                    fightingDiff += player.actualScoreDelta - player.expectedScoreDelta
                    unexplainedTileDelta += player.unexplainedTileDelta

                teamStats = TeamStats(
                    tileCount=tileCount,
                    score=score,
                    standingArmy=standingArmy,
                    cityCount=cities,
                    fightingDiff=fightingDiff,
                    unexplainedTileDelta=unexplainedTileDelta,
                    teamId=curTeamId,
                    teamPlayers=teamPlayers,
                    livingPlayers=[p for p in teamPlayers if not self.players[p].dead],
                    turn=self.turn,
                    deserts=deserts)

                self._team_stats[curTeamId] = teamStats
                if curTeamId == teamId:
                    curStats = teamStats

        return curStats

    def get_team_stats_lookup_by_team_id(self) -> typing.List[TeamStats]:
        if self._team_stats[0] is None or self._team_stats[0].turn != self.turn:
            self.get_team_stats_by_team_id(-1)  # force build
        return self._team_stats

    def get_team_stats(self, teamPlayer: int) -> TeamStats:
        if teamPlayer == -1:
            targetTeam = -1
        else:
            targetTeam = self.players[teamPlayer].team

        return self.get_team_stats_by_team_id(targetTeam)

    def is_player_friendly(self, player: int):
        return self.team_ids_by_player_index[player] == self.friendly_team

    def is_tile_friendly(self, tile: Tile) -> bool:
        if self.friendly_team == self.team_ids_by_player_index[tile._player]:
            return True
        return False

    def is_tile_enemy(self, tile: Tile) -> bool:
        if self.team_ids_by_player_index[tile._player] != self.friendly_team and tile._player >= 0:
            return True

        return False

    def is_tile_on_team_with(self, tile: Tile, player: int) -> bool:
        if self.team_ids_by_player_index[player] == self.team_ids_by_player_index[tile._player]:
            return True

        return False

    def is_tile_on_team(self, tile: Tile, team: int) -> bool:
        if team == self.team_ids_by_player_index[tile._player]:
            return True

        return False

    def is_player_on_team_with(self, player1: int, player2: int) -> bool:
        if self.team_ids_by_player_index[player1] == self.team_ids_by_player_index[player2]:
            return True

        return False

    def is_player_on_team(self, player: int, team: int) -> bool:
        if self.team_ids_by_player_index[player] == team:
            return True

        return False

    def iterate_tile_set(self, tileSet: TileSet) -> typing.Iterator[Tile]:
        if isinstance(tileSet, set):
            return iter(tileSet)

        return (self.tiles_by_index[i] for i, isInSet in enumerate(tileSet.raw) if isInSet)

    # Applies a tile update event from the server. Call this method directly to pretend a server update happend to a tile in tests. Changes player tile ownership, or mountain to city, etc, and fires events
    def update_visible_tile(
            self,
            x: int,
            y: int,
            tile_type: int,
            tile_army: int,
            is_city: bool = False,
            is_general: bool = False,
            is_desert: bool = False):
        """
        Call this AFTER calling map.update_turn.
        ONLY call this ONCE per turn per tile, or the first deltas will be replaced by the final delta.
        THEN once all tile updates are queued, call map.update() to process all the updates into tile movements.

        @param x:
        @param y:
        @param tile_type:
        @param tile_army:
        @param is_city:
        @param is_general:
        @param is_desert:
        @return:
        """
        curTile: Tile = self.grid[y][x]
        wasCity = curTile.isCity
        wasVisible = curTile.visible
        wasDiscovered = curTile.discovered
        wasGeneral = curTile.isGeneral
        wasLookout = curTile.isLookout
        wasObservatory = curTile.isObservatory
        wasDesert = curTile.isDesert

        if curTile.isCity and tile_type >= TILE_EMPTY and not is_city:
            curTile.isCity = False
        if is_desert:
            curTile.isDesert = True

        # does the ACTUAL tile update
        maybeMoved = curTile.update(self, tile_type, tile_army, is_city, is_general)

        if tile_type == TILE_OBSERVATORY:
            self.observatories.add(curTile)
        if tile_type == TILE_LOOKOUT:
            self.lookouts.add(curTile)

        if not is_general and tile_type >= TILE_EMPTY and curTile.isGeneral:
            curTile.isGeneral = False

        self.army_moved_grid[y][x] = maybeMoved
        if curTile.delta.oldOwner != curTile.delta.newOwner:
            curTile.turn_captured = self.turn
            for eventHandler in self.notify_tile_captures:
                eventHandler(curTile)
            for eventHandler in self.notify_tile_deltas:
                eventHandler(curTile)
        if curTile.delta.armyDelta != 0:
            for eventHandler in self.notify_tile_deltas:
                eventHandler(curTile)
        if wasCity != curTile.isCity:
            for eventHandler in self.notify_city_found:
                eventHandler(curTile)
            if self.has_watchtower and not is_city and not is_general:
                self.ensure_watchtower_visibles(curTile)

        if curTile.delta.discovered and self.is_walled_city_game and curTile.isNeutral and is_city and curTile.army < self.walled_city_base_value:
            logbook.info(f'Setting set_walled_cities lower... from {self.walled_city_base_value} to {curTile.army} because of {curTile}')
            self.set_walled_cities(curTile.army)

        if wasDiscovered != curTile.discovered:
            for eventHandler in self.notify_tile_discovered:
                eventHandler(curTile)
            if self.has_watchtower and (is_city or is_general):
                self.ensure_watchtower_visibles(curTile)
            if curTile.isMountain:
                curTile.overridePathable = None

        # if curTile.isSwamp and not wasSwamp:
        #     self.swamps.add(curTile)

        if not wasDesert and curTile.isDesert:
            self.deserts.add(curTile)

        if wasVisible != curTile.visible:
            for eventHandler in self.notify_tile_vision_changed:
                eventHandler(curTile)
        if curTile.isLookout and not wasLookout:
            self.ensure_lookout_visibles(curTile)
            self.lookouts.add(curTile)

        if curTile.isObservatory and not wasObservatory:
            self.ensure_observatory_visibles(curTile)
            self.observatories.add(curTile)

        if wasGeneral != curTile.isGeneral:
            for eventHandler in self.notify_general_revealed:
                eventHandler(curTile)
            if curTile.isGeneral and curTile.visible:
                logbook.info(f' SET map.generals[{curTile.player}] = {curTile} IN map.py (was {self.generals[curTile.player]})')
                # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_visible_general_reveal_clears_orphaned_fog_pin_flag -
                # live ffa pUUy0ztZL t124 (GENDIAG VIOLATION 'map.generals[5] overwrite
                # 15,8 -> 21,9; prev still isGeneral'): an authoritative server reveal
                # overwrites generals[p] while a previous fog PIN tile keeps its
                # isGeneral flag, rendering a phantom '+' marker in the player's
                # color forever. Invisible prev gens were fog guesses now disproved.
                prevGen = self.generals[curTile.player]
                if prevGen is not None and prevGen is not curTile and prevGen.isGeneral:
                    # Tests/test_GeneralTrade.py (oldGenHidden variants) + live ffa
                    # pUUy0ztZL t124 (GENDIAG VIOLATION 'map.generals[5] overwrite
                    # 15,8 -> 21,9; prev still isGeneral'): an authoritative reveal
                    # can overwrite generals[p] while a previous fog PIN keeps its
                    # isGeneral flag -> phantom '+' marker in the player's color.
                    # The flag cannot be cleared here: during a general trade the
                    # hidden swapped-away general also satisfies this branch and must
                    # keep its flag for _detect_and_repair_general_trade's rebind.
                    # Defer to _clear_orphaned_general_markers after trade repair.
                    self._orphanedGeneralCandidates.add(prevGen)
                    logbook.error(
                        f'GENDIAG VIOLATION map.generals[{curTile.player}] overwrite {prevGen} -> {curTile}; '
                        f'prev still isGeneral own={prevGen.player}')
                self.generals[curTile.player] = curTile
                self.players[curTile.player].general = curTile
            elif curTile.visible:
                for i, t in enumerate(self.generals):
                    if i >= len(self.players):
                        break
                    if t == curTile:
                        logbook.info(f' SET p{i} map.generals[{i}] = NONE IN map.py (was {self.generals[curTile.delta.oldOwner]})')
                        self.generals[i] = None
                    player = self.players[i]
                    if player.general == curTile:
                        player.general = None
            else:
                logbook.error(f' WTF is going on with generals?? tile {curTile}  delta {curTile.delta}  isGeneral{curTile.isGeneral} wasGeneral{wasGeneral}')
                logbook.error(f'    generals {str(self.generals)}')

                # curTile.isGeneral = False
                # for i, maybeNotGen in list(enumerate(self.generals)):
                #     if maybeNotGen is not None and maybeNotGen.player != i:
                #         maybeNotGen.isCity = True
                #         maybeNotGen.isGeneral = False
                #         self.generals[i] = None

    def update(self, bypassDeltas: bool = False):
        """
        Expects _applyUpdateDiff to have been run to update the hidden _grid info first.
        Expects update_turn() to have been called with the new turn already.
        Expects update_visible_tile to have been called already for all tiles with updates.
        Expects scores to have been recreated from latest data.

        @param bypassDeltas: If passes, fog-city-and-army-increments will not be applied this turn, and tile-movement deltas will not be tracked.
        """

        for player in self.players:
            player.lastCityCount = player.cityCount
            player.knownScoreDelta = 0
            # player.last_fighting_with_player = player.fighting_with_player
            # player.fighting_with_player = -1

        if self.complete and not self.result and self.remainingPlayers > 2:  # Game Over - Ignore Empty Board Updates in FFA
            return self

        # Tests: Tests/test_GeneralTrade.py - detect a mutual general capture
        # (general trade) from the raw tile deltas and repair the fog map state
        # (owners/armies/generals) BEFORE the normal fog increment pass applies
        # this turn's bonuses onto the repaired values.
        self._detect_and_repair_general_trade()

        for curTile in self.get_all_tiles():
            if curTile.isCity and curTile.delta.oldOwner != curTile.delta.newOwner and not curTile.delta.gainedSight and curTile.delta.newOwner != -1:
                oldOwner = curTile.delta.oldOwner
                newOwner = curTile.player
                # if self.remainingPlayers > 2 or not self.is_city_bonus_turn:
                #     curTile.
                if oldOwner != -1:
                    logbook.info(f'CITY_COUNT: decrementing p{oldOwner}s cities (was {self.players[oldOwner].cityCount}) due to {str(curTile)} flipping to p{newOwner}')
                    self.players[oldOwner].cityCount -= 1

                logbook.info(f'CITY_COUNT: ^ + INCREMENTING p{newOwner}s cities (was {self.players[newOwner].cityCount}) due to {str(curTile)} flipping to p{newOwner}')
                self.players[newOwner].cityCount += 1

            if curTile.delta.gainedSight:
                self.visible_tiles.add(curTile)
            elif curTile.delta.lostSight:
                self.visible_tiles.discard(curTile)

        for i in range(len(self.scoreHistory) - 1, 0, -1):
            self.scoreHistory[i] = self.scoreHistory[i - 1]
        self.scoreHistory[0] = self.scores

        self._update_player_information(bypassDeltas=bypassDeltas)

        for player in self.players:
            if player is not None:
                player.cities = []
                player.tiles = []
                player.deserts = []
                player.swamps = []
                player.visibleStandingArmy = 0
                player.lostSwamps = 0

        # right now all tile deltas are completely raw, as applied by the raw server update, with the exception of lost-vision-fog.

        if not bypassDeltas:
            if self.is_city_bonus_turn:
                for curTile in self.tiles_by_index:
                    if curTile.isSwamp:
                        if not curTile.visible and curTile.player >= 0:
                            curTile.army -= 1
                            if curTile.army <= 0:
                                curTile.player = -1

        for curTile in self.tiles_by_index:
            # if curTile.isSwamp:
            #     self.swamps.add(curTile)
            # if curTile.isDesert:
            #     self.deserts.add(curTile)
            if curTile.player == -1:
                if curTile.isSwamp and curTile.delta.oldOwner >= 0:
                    self.players[curTile.delta.oldOwner].lostSwamps += 1
                continue

            player = self.players[curTile.player]
            player.tiles.append(curTile)
            if curTile.visible:
                player.visibleStandingArmy += curTile.army - 1

            if curTile.isCity:
                player.cities.append(curTile)
            if curTile.isDesert:
                player.deserts.append(curTile)
            if curTile.isSwamp:
                if curTile.visible:
                    player.swamps.append(curTile)

        if not bypassDeltas:
            self.detect_movement_and_populate_unexplained_diffs()

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_when_en_chasing_near_fog -
            # moves and fights resolve BEFORE army growth in real generals.io ("each turn, both
            # players' moves and any fights are resolved first; army growth is applied afterward"),
            # and the game server sim matches that. Applying fog production after movement detection
            # keeps source remnants and fight outcomes consistent: e.g. a fog general with 40 that
            # attacks out all-but-one sends 39 and only then grows its remnant to 2, instead of the
            # pre-incremented 41 mis-deriving a 40-man move and a remnant of 1.
            if self.is_city_bonus_turn:
                for curTile in self.tiles_by_index:
                    if curTile.isCity or curTile.isGeneral:
                        if not curTile.visible and curTile.player >= 0:
                            curTile.army += 1

            if self.is_army_bonus_turn:
                for curTile in self.tiles_by_index:
                    if not curTile.visible and curTile.player >= 0 and not curTile.isDesert:
                        curTile.army += 1

        self.update_reachable()

        # we know our players city count + his general because we can see all our own cities
        self.players[self.player_index].cityCount = len(self.players[self.player_index].cities) + 1
        for teammate in self.teammates:
            self.players[teammate].cityCount = len(self.players[teammate].cities) + 1

        # Tests: Tests/test_GeneralTrade.py - on a trade WE participated in,
        # the opponent's ENTIRE territory is our own former land, so their
        # exact cities+general count is fully known to us (fog-repaired tiles
        # are already in player.cities); the heuristics cannot see this and
        # would leave a stale/over-counted value that poisons tracker
        # inferences. An observed trade between other players does NOT carry
        # perfect info, so it must not run this path.
        if self.general_trade is not None and self.general_trade.player == self.player_index:
            self.players[self.general_trade.opponent].cityCount = len(self.players[self.general_trade.opponent].cities) + 1

        # Tests/test_FfaGeneralTrade.py::test_map__ffa_trade__city_estimates:
        # score-history heuristics cannot relabel a transferred city estimate
        # back to its old player. Known city tiles provide a lower bound.
        for trade in self.general_trades:
            if self.player_index in (trade.player, trade.opponent):
                continue
            self._restore_observer_trade_city_counts(trade.player, trade.opponent)

        self._clear_orphaned_general_markers()

        return self

    def _clear_orphaned_general_markers(self) -> None:
        """Clears isGeneral flags left behind on fog-prediction tiles after the real
        general slot they were pinned under was overwritten by an authoritative
        reveal. Runs AFTER trade repair so a hidden traded-away general - which the
        repair rebinds into its new owner's generals slot - keeps its flag, while a
        disproved pin that no slot references anymore loses it.
        Tests/test_ArmyTracker.py::test_visible_general_reveal_clears_orphaned_fog_pin_flag
        Tests/test_GeneralTrade.py oldGenHidden variants (must not clear traded gens).
        Live repro: ffa pUUy0ztZL t124 left a phantom fG at 15,8 for 100+ turns."""
        if not self._orphanedGeneralCandidates:
            return
        candidates = self._orphanedGeneralCandidates
        self._orphanedGeneralCandidates = set()
        for orphan in candidates:
            if not orphan.isGeneral:
                continue
            if orphan in self.generals:
                # Trade repair rebound this real general into another player's slot.
                continue
            logbook.info(f' clearing orphaned general flag on {orphan} - no generals slot references it after reveal')
            orphan.isGeneral = False
            for i in range(len(self.players)):
                if self.players[i].general is orphan:
                    self.players[i].general = None

    def _restore_observer_trade_city_counts(self, pA: int, pB: int) -> None:
        """Apply the opposite player's prior city estimate, bounded by known cities."""
        for recipient, donor in ((pA, pB), (pB, pA)):
            inheritedCount = self._pre_trade_city_counts[donor]
            knownCount = sum(
                1 for tile in self.tiles_by_index
                if tile.player == recipient and tile.isCity and not tile.isTempFogPrediction) + 1
            self.players[recipient].cityCount = max(inheritedCount, knownCount)
            self.players[recipient].lastCityCount = inheritedCount

    def _detect_and_repair_general_trade(self) -> None:
        """
        Detects a mutual general capture (general trade) from this turn's raw
        tile deltas and repairs the fog map accordingly, BEFORE the normal fog
        increment pass applies bonuses.

        Detection: a visible enemy general that changed owner to us this turn
        (isGeneral stayed true - the flag never flips in the diffs) while our
        own cached general is still a general but is now hidden or owned by
        that enemy. Both players remain alive on the scoreboard.

        Repair: every tile that was ours last turn (delta.oldOwner == us) and
        lost vision this turn belongs to the opponent now, at
        ceil(delta.oldArmy/2) (the trade halves all transferred non-general
        land; our submitted attack source only contributed its pre-move
        reserve before halving). These values are pre-bonus - the normal fog
        increment pass below applies this turn's city/general/swamp/army
        bonuses to reach the exact post-bonus armies. The hidden old general's
        residual is inferred from the opponent scoreboard once every other
        transferred enemy tile is accounted.
        Tests: Tests/test_GeneralTrade.py test_sim__general_trade__bot_fog_state,
        test_live_map__general_trade__apply_server_update.
        """
        us = self.player_index

        # Tests: Tests/test_FfaGeneralTrade.py - consume server general_trade
        # notifications whose effect turn is this update BEFORE the
        # delta-driven detection; each resolved pair registers once (dedup
        # across notification + visual detection) and applies the observer
        # repair (fog land swap + general refs) so later heuristics see a
        # consistent board. Anonymous notifications never resolve a pair.
        remaining: typing.List[GeneralTradeNotification] = []
        for notification in self._pending_trade_notifications:
            if notification.player_a is None or notification.player_b is None:
                # anonymous (SilentWar): never resolves a pair on its own
                continue
            if notification.server_turn + 1 != self.turn:
                # a message for a LATER effect turn stays queued; a stale one
                # (effect turn already passed) is dropped rather than applied
                # to the wrong future update
                if notification.server_turn + 1 > self.turn:
                    remaining.append(notification)
                continue
            pA, pB = notification.player_a, notification.player_b
            if pA == us or pB == us:
                # a self-involving pair uses the normal visual self-detection
                # below (it keeps our old-general identity); the notification
                # pair is authoritative for the opponent side
                self._self_trade_notification_opponent = pB if pA == us else pA
                continue
            self._apply_observer_general_trade(pA, pB, self.turn)
        self._pending_trade_notifications = remaining
        # keep the dedup record bounded to recent turns
        self._applied_trade_keys = {k for k in self._applied_trade_keys if k[0] >= self.turn - 100}

        oldGen = self.generals[us] if self.generals[us] is not None else None

        newGen: Tile | None = None
        for tile in self.get_all_tiles():
            if (tile.isGeneral
                    and tile.visible
                    and tile.player == us
                    and tile is not oldGen):
                newGen = tile
                break

        if newGen is None or oldGen is None or not oldGen.isGeneral or (oldGen.visible and oldGen.player == us):
            # Tests: Tests/test_GeneralTrade.py - observer-map fallback: a
            # player that is ALIVE on the scoreboard but whose entire visible
            # land mass just flipped to a specific enemy is a trade signature
            # an observer can detect even with both generals hidden (a normal
            # capture would make the victim's scoreboard tiles hit 0/dead).
            self._detect_observer_general_trade()
            if self.general_trade is not None:
                self._normalize_general_trade_deltas()
            return

        # Tests: Tests/test_FfaGeneralTrade.py - a server notification that
        # named our pair is authoritative for the opponent, beating the
        # tile-delta inference when the enemy gen was previously unseen.
        opponent = newGen.delta.oldOwner
        if opponent < 0 and self._self_trade_notification_opponent >= 0:
            opponent = self._self_trade_notification_opponent
        if opponent < 0:
            # the previously unseen enemy general: infer the trader from our old
            # general's new owner, else the only other living enemy player.
            if oldGen.visible and oldGen.player >= 0:
                opponent = oldGen.player
            else:
                aliveEnemies = [p.index for p in self.players
                                if p.index != us and p.index not in self.teammates
                                and not self.scores[p.index].dead and self.scores[p.index].tiles > 0]
                opponent = aliveEnemies[0] if len(aliveEnemies) == 1 else -1
        self._self_trade_notification_opponent = -1
        if opponent < 0 or opponent == us or self.is_player_on_team_with(opponent, us):
            return
        if self.scores[us].dead or self.scores[opponent].dead:
            return

        selfTrade = GeneralTrade(player=us, opponent=opponent, old_general=oldGen, new_general=newGen, turn=self.turn)
        # register via the dedup path so init_turn's general_trades iteration
        # reaches self trades too (compat general_trade prefers self pairs).
        self._queue_trade_event(selfTrade)
        logbook.info(f'GENERAL TRADE DETECTED: our gen {str(oldGen)} <-> p{opponent} gen {str(newGen)}')

        # rebind generals + player general refs to the NEW identities
        self.generals[us] = newGen
        self.generals[opponent] = oldGen
        self.players[us].general = newGen
        self.players[opponent].general = oldGen
        # TEMPORARY DIAGNOSTIC (general-coloring investigation): record every
        # general rebind and flag refs whose tile owner does not match the slot
        logbook.info(
            f'GENDIAG SELF-TRADE rebind t{self.turn}: generals[{us}]={newGen}(own={newGen.player},G={newGen.isGeneral}) '
            f'generals[{opponent}]={oldGen}(own={oldGen.player},G={oldGen.isGeneral},v={oldGen.visible}) '
            f'newGenOldOwner={newGen.delta.oldOwner} oldGenOldOwner={oldGen.delta.oldOwner}')
        if oldGen.player == us and oldGen.visible:
            logbook.error(
                f'GENDIAG VIOLATION self-trade bound OUR still-visible-owned general {oldGen} to p{opponent} '
                f'(newGen={newGen} own={newGen.player} oldOwner={newGen.delta.oldOwner})')

        # our submitted attack source keeps only ceil(reserve/2) - and only
        # when our submitted move was actually the trade attack onto the new
        # general (a stale/unrelated last move must not skew the source).
        ourSource: Tile | None = None
        ourSourceReserve = -1
        if self.last_player_index_submitted_move is not None:
            src, dst, moveHalf = self.last_player_index_submitted_move
            if dst.x == newGen.x and dst.y == newGen.y:
                ourSource = self.GetTile(src.x, src.y)
                ourSourceReserve = (src.delta.oldArmy + 1) // 2 if moveHalf else 1

        # repair all fog tiles that were ours last turn: they are the
        # opponent's halved land now (pre-bonus armies; the fog increment pass
        # in update() applies this turn's city/general/swamp/army bonuses).
        for tile in self.get_all_tiles():
            if tile.visible or tile.delta.oldOwner != us or tile.isMountain:
                continue
            if tile is oldGen:
                continue
            halved = (tile.delta.oldArmy + 1) // 2
            if tile is ourSource:
                halved = (ourSourceReserve + 1) // 2
            # do not clear isGeneral/isCity flags or the fog/lostSight state
            tile.player = opponent
            tile.army = halved
            tile.delta.newOwner = opponent
            tile.delta.friendlyCaptured = False
            tile.delta.armyMovedHere = False

        # the old general is always the opponent's general now, even when its
        # exact army cannot be inferred - never leave it as confident neutral.
        if not oldGen.visible:
            oldGen.player = opponent
            oldGen.isGeneral = True
            oldGen.delta.newOwner = opponent
            oldGen.delta.friendlyCaptured = False

            # infer the exact residual army from the opponent's scoreboard,
            # but only when every other transferred enemy tile's final owner
            # AND army is exactly accounted for (a fog swamp that halves to 1
            # then decays neutral must not be counted as an owned tile, and
            # the army bonus must not 'revive' it back).
            ownedEnemyTiles = []
            exactOwnership = True
            for t in self.get_all_tiles():
                if t is oldGen:
                    continue
                expectedOwned = t.player == opponent
                # project post-bonus swamp decay for fog tiles: an owned swamp
                # whose repaired value decays to 0 becomes neutral, not enemy land
                if expectedOwned and not t.visible and t.isSwamp and self.is_city_bonus_turn:
                    if t.army - 1 <= 0:
                        expectedOwned = False
                if expectedOwned:
                    ownedEnemyTiles.append(t)
            # the hidden old general itself is the remaining transferred tile:
            # its residual is only exact when every other enemy tile is known.
            if len(ownedEnemyTiles) + 1 != self.scores[opponent].tiles:
                exactOwnership = False
                logbook.warn(f'GENERAL TRADE: cannot infer hidden old general army, opponent tile count {self.scores[opponent].tiles} != known {len(ownedEnemyTiles)}+1')

            if exactOwnership:
                knownArmy = 0
                for t in ownedEnemyTiles:
                    # visible enemy tiles already carry exact post-bonus armies
                    # from the diff; only fog-repaired tiles need projected bonuses
                    final = t.army
                    if not t.visible:
                        if self.is_city_bonus_turn:
                            if t.isCity or t.isGeneral:
                                final += 1
                            if t.isSwamp:
                                final -= 1
                        if self.is_army_bonus_turn and not t.isDesert:
                            final += 1
                    knownArmy += final
                residual = self.scores[opponent].total - knownArmy
                # undo the bonuses the fog increment pass will apply to the
                # general (a desert general does not get the army bonus)
                preBonus = residual
                if self.is_city_bonus_turn:
                    preBonus -= 1
                if self.is_army_bonus_turn and not oldGen.isDesert:
                    preBonus -= 1
                if preBonus < 0:
                    raise AssertionError(f'GENERAL TRADE: hidden old general residual {residual} -> preBonus {preBonus} < 0, conservation inputs inconsistent (owned {len(ownedEnemyTiles)} tiles, scoreboard {self.scores[opponent].tiles}/{self.scores[opponent].total})')
                oldGen.army = preBonus

        self._normalize_general_trade_deltas()

    def _normalize_general_trade_deltas(self) -> None:
        """
        Zeroes the swap-direction unexplained/armyMovedHere deltas for both
        traded players so ordinary movement inference in
        detect_movement_and_populate_unexplained_diffs does not try to
        reconstruct dozens of fake moves/emergences out of the bulk transfer.
        """
        # Tests: Tests/test_FfaGeneralTrade.py - normalize for EVERY recorded
        # pair this turn, not just the compat first; a cross-pair flip
        # (1->3 when 1/2 and 3/4 traded) is NOT a swap artifact, so each
        # tile's transfer must match a specific pair, not just the union.
        tradePairs = [(t.player, t.opponent) for t in self.general_trades]
        traded = self.traded_players_this_turn
        for tile in self.get_all_tiles():
            isSwapTransfer = (
                # a flip strictly between the two members of a recorded pair
                # (or to neutral decay within it) is a swap transfer
                any((tile.delta.oldOwner == pA and tile.delta.newOwner in (pB, -1))
                    or (tile.delta.oldOwner == pB and tile.delta.newOwner in (pA, -1))
                    for pA, pB in tradePairs)
                # only previously-UNKNOWN ownership (oldOwner<0: a raw
                # revealed tile) claimed by a traded player is a swap gain;
                # a cross-pair flip (1->3 between pairs 1/2 and 3/4) or a
                # real third-party move into traded land is NOT a swap
                or (tile.delta.oldOwner < 0
                    and tile.delta.oldOwner != tile.delta.newOwner
                    and tile.delta.newOwner in traded))
            if isSwapTransfer:
                tile.delta.unexplainedDelta = 0
                tile.delta.armyMovedHere = False

        for pIdx in traded:
            self.players[pIdx].unexplainedTileDelta = 0

    def _apply_observer_general_trade(self, pA: int, pB: int, turn: int) -> None:
        """
        Applies a resolved OBSERVED general trade between two other players
        (server notification or confirmed visual signature): fog-remembered
        tiles of each pair member flip to the other at ceil(oldArmy/2)
        (pre-bonus - the normal fog increment pass applies this turn's
        bonuses), and the generals/player.general references exchange.
        Visible server updates stay authoritative. Anonymous/unresolved pairs
        never reach here.
        Tests: Tests/test_FfaGeneralTrade.py
        """
        # dedup before mutating
        key = self._trade_key(turn, pA, pB)
        if key in self._applied_trade_keys:
            return
        if pA == pB or pA < 0 or pB < 0:
            return
        if pA == self.player_index or pB == self.player_index:
            return
        if self.is_player_on_team_with(pA, pB):
            return
        if self.scores[pA].dead or self.scores[pB].dead:
            return

        # generals exchange identity using the PRE-UPDATE known refs (the raw
        # diff pass may already have rewritten/cleared self.generals); a
        # never-seen player's ref is None. A newly VISIBLE general tile owned
        # by the recipient is authoritative and wins over a stale ref.
        genA = self._pre_trade_generals[pA] if pA < len(self._pre_trade_generals) else self.generals[pA]
        genB = self._pre_trade_generals[pB] if pB < len(self._pre_trade_generals) else self.generals[pB]
        # any visible server general tile owned by the recipient is the real
        # ref - don't let a stale pre-trade ref (or None) erase it
        for tile in self.get_all_tiles():
            if not tile.visible or not tile.isGeneral:
                continue
            if tile.player == pB:
                genA = tile
            elif tile.player == pA:
                genB = tile

        # fog-remembered territory: oldOwner A tiles that are still fog go to
        # B at halved armies and vice versa; visible tiles were already
        # updated authoritatively by the server diff. Original general tiles
        # (pre-ref set) are EXCLUDED from halving even when the raw update
        # temporarily cleared their isGeneral flag.
        originalGenSet = {g for g in (genA, genB) if g is not None}
        for tile in self.get_all_tiles():
            if tile.visible or tile.isMountain or tile in originalGenSet or tile.isGeneral:
                continue
            if tile.delta.oldOwner == pA:
                tile.player = pB
                tile.army = (tile.delta.oldArmy + 1) // 2
                tile.delta.newOwner = pB
                tile.delta.friendlyCaptured = False
                tile.delta.armyMovedHere = False
            elif tile.delta.oldOwner == pB:
                tile.player = pA
                tile.army = (tile.delta.oldArmy + 1) // 2
                tile.delta.newOwner = pA
                tile.delta.friendlyCaptured = False
                tile.delta.armyMovedHere = False

        self.generals[pA] = genB
        self.generals[pB] = genA
        self.players[pA].general = genB
        self.players[pB].general = genA
        # TEMPORARY DIAGNOSTIC (general-coloring investigation): record every
        # general rebind and flag refs whose tile owner does not match the slot
        us = self.player_index
        logbook.info(
            f'GENDIAG OBSERVER-TRADE rebind t{self.turn}: p{pA}<->p{pB} us={us} '
            f'generals[{pA}]={genB} generals[{pB}]={genA}')
        if pA == us or pB == us:
            logbook.error(f'GENDIAG VIOLATION observer trade rebind included US p{us}: p{pA}<->p{pB}')
        for slot, tile in ((pA, genB), (pB, genA)):
            if tile is not None and tile.player == us:
                logbook.error(f'GENDIAG VIOLATION observer trade bound OUR tile {tile} to p{slot}')
        if genA is not None and not genA.visible:
            # the player setter guards owner-writes on isGeneral tiles; clear
            # the flag, write the new owner, then restore it so the swapped
            # general stays a general (never becomes a city)
            genA.isGeneral = False
            genA.player = pB
            genA.isGeneral = True
            genA.delta.newOwner = pB
        if genB is not None and not genB.visible:
            genB.isGeneral = False
            genB.player = pA
            genB.isGeneral = True
            genB.delta.newOwner = pA

        # Tests: Tests/test_FfaGeneralTrade.py - territorial city estimates
        # swap with the land: each player inherits the other's remembered
        # cityCount, floored at what we can still confirm (known visible
        # cities + general); the normal heuristic recalc below may refine it
        # upward but must never UNDO the swap with stale counts.
        self._restore_observer_trade_city_counts(pA, pB)

        trade = GeneralTrade(player=pA, opponent=pB, old_general=genA, new_general=genB, turn=turn)
        if self._queue_trade_event(trade):
            logbook.info(f'OBSERVED GENERAL TRADE: p{pA} <-> p{pB} (turn {turn})')
            self._normalize_general_trade_deltas()

    def _detect_observer_general_trade(self) -> None:
        """
        Detects a general trade between two OTHER players on an observer map:
        a living player (scoreboard tiles > 0, not dead) whose entire visible
        land flipped to a specific enemy this turn cannot have been captured
        normally (that would zero their tiles/kill them), so the flip must be
        a mutual general swap. Sets self.general_trade with only the player
        pair; no fog repair is attempted for un-witnessed swaps.
        """
        # Tests: Tests/test_FfaGeneralTrade.py - an observed pair is justified
        # when either (a) known general tiles swapped owners while both stay
        # alive on the scoreboard, or (b) >=2 CONFIRMED previously-visible
        # (not gainedSight, not imperfect) tiles flipped oldA->newB while both
        # stay alive - one normal attack cannot flip >=2 tiles away from a
        # living player, so the flip must be a mutual swap. No requirement
        # that the old land all be hidden this turn (newly gained opposing
        # land can legitimately be visible too). Every disjoint confirmed
        # pair applies via the shared repair path; dedup prevents double
        # application when a notification already registered the pair.
        confirmedPairs: typing.Set[typing.Tuple[int, int]] = set()

        # (a) known generals that visibly swapped owners
        for pIdx in range(len(self._pre_trade_generals)):
            genTile = self._pre_trade_generals[pIdx]
            if genTile is None:
                continue
            newOwner = genTile.delta.newOwner
            if (newOwner >= 0 and newOwner != pIdx and newOwner != self.player_index
                    and pIdx != self.player_index
                    and pIdx < len(self.scores) and newOwner < len(self.scores)
                    and not self.scores[pIdx].dead and not self.scores[newOwner].dead):
                confirmedPairs.add((min(pIdx, newOwner), max(pIdx, newOwner)))

        # (b) >=2 confirmed prev-visible one-directional flips
        lostCounts: typing.Dict[typing.Tuple[int, int], int] = {}
        for tile in self.get_all_tiles():
            if (tile.delta.oldOwner >= 0
                    and tile.delta.newOwner >= 0
                    and tile.delta.oldOwner != tile.delta.newOwner
                    and tile.was_visible_last_turn()
                    and not tile.delta.imperfectArmyDelta):
                key = (tile.delta.oldOwner, tile.delta.newOwner)
                lostCounts[key] = lostCounts.get(key, 0) + 1
        for (oldOwner, newOwner), count in lostCounts.items():
            if count < 2:
                continue
            if oldOwner == self.player_index or newOwner == self.player_index:
                continue
            if self.scores[oldOwner].dead or self.scores[newOwner].dead:
                continue
            if self.is_player_on_team_with(oldOwner, newOwner):
                continue
            confirmedPairs.add((min(oldOwner, newOwner), max(oldOwner, newOwner)))

        for lo, hi in sorted(confirmedPairs):
            self._apply_observer_general_trade(lo, hi, self.turn)

    def init_grid_movable(self):
        forceMovableCityGenVisible = self.has_misty_veil and self.has_watchtower
        for x in range(self.cols):
            for y in range(self.rows):
                tile = self.grid[y][x]
                if len(tile.adjacents) != 0:
                    continue

                if self.has_misty_veil:
                    # normally we dont need this because you can't see a tile first by capturing it, but with misty veil the only way to reveal a tile is to capture it (normally) so tiles adjacency is themselves
                    tile.adjacents.append(tile)

                movableTile = self.GetTileModifierSafe(x - 1, y)
                if movableTile is not None and movableTile not in tile.movable:
                    if not self.has_misty_veil or (forceMovableCityGenVisible and (movableTile.isCity or movableTile.isGeneral)):
                        tile.adjacents.append(movableTile)
                        movableTile.visibleTo.append(tile)
                    tile.movable.append(movableTile)
                movableTile = self.GetTileModifierSafe(x + 1, y)
                if movableTile is not None and movableTile not in tile.movable:
                    if not self.has_misty_veil or (forceMovableCityGenVisible and (movableTile.isCity or movableTile.isGeneral)):
                        tile.adjacents.append(movableTile)
                        movableTile.visibleTo.append(tile)
                    tile.movable.append(movableTile)
                movableTile = self.GetTileModifierSafe(x, y - 1)
                if movableTile is not None and movableTile not in tile.movable:
                    if not self.has_misty_veil or (forceMovableCityGenVisible and (movableTile.isCity or movableTile.isGeneral)):
                        tile.adjacents.append(movableTile)
                        movableTile.visibleTo.append(tile)
                    tile.movable.append(movableTile)
                movableTile = self.GetTileModifierSafe(x, y + 1)
                if movableTile is not None and movableTile not in tile.movable:
                    if not self.has_misty_veil or (forceMovableCityGenVisible and (movableTile.isCity or movableTile.isGeneral)):
                        tile.adjacents.append(movableTile)
                        movableTile.visibleTo.append(tile)
                    tile.movable.append(movableTile)

                if not self.has_misty_veil:
                    adjTile = self.GetTileModifierSafe(x - 1, y - 1)
                    if adjTile is not None and adjTile not in tile.adjacents:
                        tile.adjacents.append(adjTile)
                        adjTile.visibleTo.append(tile)
                    adjTile = self.GetTileModifierSafe(x + 1, y - 1)
                    if adjTile is not None and adjTile not in tile.adjacents:
                        tile.adjacents.append(adjTile)
                        adjTile.visibleTo.append(tile)
                    adjTile = self.GetTileModifierSafe(x - 1, y + 1)
                    if adjTile is not None and adjTile not in tile.adjacents:
                        tile.adjacents.append(adjTile)
                        adjTile.visibleTo.append(tile)
                    adjTile = self.GetTileModifierSafe(x + 1, y + 1)
                    if adjTile is not None and adjTile not in tile.adjacents:
                        tile.adjacents.append(adjTile)
                        adjTile.visibleTo.append(tile)

                if tile.isObservatory:
                    self.ensure_observatory_visibles(tile)
                if tile.isLookout:
                    self.ensure_lookout_visibles(tile)
                if (tile.isGeneral or tile.isCity) and self.has_watchtower:
                    self.ensure_watchtower_visibles(tile)

                if tile.isGeneral:
                    if tile.player == -1:
                        raise AssertionError(f'Cant have neutral generals idiot')

                    # TEMPORARY DIAGNOSTIC (general-coloring investigation): flag
                    # a second isGeneral tile claiming one player's generals slot
                    prevGen = self.generals[tile.player]
                    if prevGen is not None and prevGen is not tile:
                        logbook.error(
                            f'GENDIAG VIOLATION init_grid_movable: second general {tile} overwrites '
                            f'generals[{tile.player}]={prevGen}')
                    self.generals[tile.player] = tile

                if not MapBase.DO_NOT_RANDOMIZE:
                    random.shuffle(tile.adjacents)
                    random.shuffle(tile.visibleTo)
                    random.shuffle(tile.movable)

        self.update_reachable()

    def update_reachable(self):
        pathableTiles = set()
        reachableTiles = set()
        visibleTiles = set()

        queue = deque()

        for genIdx, gen in enumerate(self.generals):
            if gen is not None:
                queue.append(gen)
                # TEMPORARY DIAGNOSTIC (general-coloring investigation): flag
                # generals[] slots whose tile owner does not match the index
                if gen.player != genIdx:
                    logbook.error(
                        f'GENDIAG VIOLATION update_reachable: generals[{genIdx}] tile {gen} owned by p{gen.player}')
                # the generals[] slot index IS the player identity; writing
                # players[gen.player] with a corrupted/neutral gen.player (-1)
                # silently rebound players[-1].general to a dead tile
                self.players[genIdx].general = gen

        minCityArmy = 10000
        maxMinCityArmy = self.walled_city_base_value
        trueMinCityArmy = 10000
        while queue:
            tile = queue.popleft()
            tile.overridePathable = None
            if tile.visible:
                visibleTiles.add(tile)
            if tile.isNeutral and tile.isCity:
                if (not tile.delta.gainedSight and tile.delta.armyDelta == 0) or (self.turn < 2 and not self.has_city_state):
                    trueMinCityArmy = min(tile.army, minCityArmy)
                    if maxMinCityArmy is None or tile.army > maxMinCityArmy:
                        minCityArmy = min(tile.army, minCityArmy)
            tileIsPathable = tile.isPathable
            if self.is_walled_city_game and not tileIsPathable and not tile.discovered and not tile.isMountain:
                tile.isCity = True
                tile.army = self.walled_city_base_value
                tileIsPathable = True
                # tile.overridePathable = True

            # if self.is_walled_city_game and tile.isCostlyNeutralCity:
            #     # tileIsPathable = True
            #     # tile.isTempFogPrediction = True
            if tile not in pathableTiles and tileIsPathable and not tile.isCostlyNeutralCity:
                pathableTiles.add(tile)
                for movable in tile.movable:
                    queue.append(movable)
                    reachableTiles.add(movable)

        if self.is_custom_map and trueMinCityArmy < 20 and self.turn < 20 and not self.has_city_state:
            logbook.info(f'Setting low cost city game...? is cityState {self.has_city_state}, modifiers {[i for i, m in enumerate(self.modifiers_by_id) if m]}')
            self.is_low_cost_city_game = True

        # UnitTests/test_LoopDetector.py::LoopDetectorUnitTests.test_passability_flip_outside_reachable_flood__invalidates_distance_matrices -
        # the len(pathableTiles) count proxy this replaces was blind to passability
        # flips outside the reachable flood (and to compensating flips): the distance
        # matrices must invalidate on ANY isObstacle flip anywhere, since the matrix
        # BFS covers the whole map regardless of generals' reachability.
        passabilityFingerprint = tuple(t.tile_index for t in self.tiles_by_index if t.isObstacle)
        if passabilityFingerprint != self._passability_fingerprint:
            try:
                self.distance_mapper.recalculate()
            except:
                pass
        self._passability_fingerprint = passabilityFingerprint

        self.pathable_tiles = pathableTiles
        self.reachable_tiles = reachableTiles
        self.visible_tiles = visibleTiles
        t = self.GetTile(2, 6)
        # print(f'map {self.player_index} - {t} pathable: {t.isPathable} isCity: {t.isCity} isObstacle: {t.isObstacle} overridePathable: {t.overridePathable} in self.pathable_tiles: {t in self.pathable_tiles}, TilePATH {Tile.PATHABLE_CITY_THRESHOLD}')
        if self.is_custom_map:
            changeWall = False
            if 2 < len(self.reachable_tiles) < 3 * len(self.tiles_by_index) / 4:
                changeWall = True
            elif self.valid_spawns:
                for s in self.valid_spawns:
                    if s not in self.reachable_tiles:
                        logbook.info(f'Increasing walled cities from {self.walled_city_base_value} to {minCityArmy} due to spawn {s} unreachable...')
                        changeWall = True
                        break

            if changeWall:
                logbook.info(f'Setting set_walled_cities... is cityState {self.has_city_state}, modifiers {[i for i, m in enumerate(self.modifiers_by_id) if m]}')
                self.set_walled_cities(minCityArmy)

    def clear_deltas_and_score_history(self):
        self.scoreHistory = [None for i in range(50)]
        self.scoreHistory[0] = list(self.scores)
        self.clear_deltas()

    def clear_deltas(self):
        for tile in self.get_all_tiles():
            tile.delta = TileDelta()
            # Make the deltas look normal, otherwise loading a map mid-game looks to the bot like these tiles all got attacked by something on army bonus turns etc.
            # if self.is_army_bonus_turn and tile.player >= 0:
            #     tile.delta.armyDelta += 1
            # if self.is_city_bonus_turn and tile.player >= 0 and (tile.isGeneral or tile.isCity):
            #     tile.delta.armyDelta += 1
        self.army_moved_grid = [[False for x in range(self.cols)] for y in range(self.rows)]
        self.army_emergences: typing.Dict[Tile, int] = {}

    def apply_custom_map_known_data(self, customMapRaw: typing.Dict[str, object]):
        self.is_custom_map = True
        # self.custom_map_name = customMapRaw['title']
        if customMapRaw['width'] != self.cols:
            raise Exception(f"width {customMapRaw['width']} mismatch with cols {self.cols}")
        if customMapRaw['height'] != self.rows:
            raise Exception(f"height {customMapRaw['height']} mismatch with rows {self.rows}")

        mapDataStr = customMapRaw['map']
        if not isinstance(mapDataStr, str):
            raise Exception(f"map {customMapRaw['map']} was not string...?")

        for tileIdx, val in enumerate(mapDataStr.split(',')):
            if tileIdx >= len(self.tiles_by_index):
                logbook.error(f'OUT OF BOUNDS CUSTOM SPLIT {tileIdx} >= {len(self.tiles_by_index)};; val was {val}')
                continue
            self.apply_custom_map_tile_str(tileIdx, val)

    def apply_custom_map_tile_str(self, tileIdx: int, val: str):
        tile = self.tiles_by_index[tileIdx]

        # light format is L_{normalTile}
        isLight = False
        if val.startswith('L_'):
            isLight = True
            val = val[2:]
            # TODO do we even care...?
            # tile.isLight = True

        # general format is g{Team(A-Z)}{Priority(0-99)|''}
        generalTeam = None
        generalPriority = 99
        isGeneral = False
        if val.startswith('g'):
            isGeneral = True
            if len(val) > 1:
                generalTeam = val[1]
                if generalTeam.isdigit():
                    generalTeam = None
                    generalPriority = int(val[1:])
                # general teams can be A-Z
                elif len(val) > 2:
                    generalPriority = int(val[2:])
            if self.valid_spawns is None:
                self.valid_spawns = set()
            self.valid_spawns.add(tile)

        # neutral army format is n{armyAmt}
        if val.startswith('n'):
            armyVal = int(val[1:])
            tile.army = armyVal
            return

        if val[0].isdigit() or val[0] == '-':
            # then this is simply a city
            tile.isCity = True
            tile.army = int(val)
            return

        if val[0] in ['m', 'o', 'l']:
            tile.isMountain = True
            tile.army = 0
            tile.player = -1
            tile.isCity = False
            tile.overridePathable = None
            # tile.discovered = True
        if val[0] == 's':
            tile.isSwamp = True
            self.swamps.add(tile)
        if val[0] == 'd':
            tile.isDesert = True
            self.deserts.add(tile)
        if val[0] == 'o':
            tile.isObservatory = True
            self.observatories.add(tile)
        if val[0] == 'l':
            tile.isLookout = True
            self.lookouts.add(tile)

    @staticmethod
    def player_had_priority_over_other(player: int, otherPlayer: int, turn: int):
        """Whether the player HAD priority on the current turns move that they sent last turn"""
        return (turn & 1 == 0) == (player > otherPlayer)

    @staticmethod
    def player_has_priority_over_other(player: int, otherPlayer: int, turn: int):
        """Whether the player WILL HAVE priority on the move they are about to make on current turn"""
        return (turn & 1 == 0) != (player > otherPlayer)

    def convert_tile_to_mountain(self, tile: Tile):
        self.pathable_tiles.discard(tile)
        if tile.isCity:
            for player in self.players:
                if tile in player.cities:
                    player.cities.remove(tile)
        tile.tile = TILE_MOUNTAIN
        tile.isCity = False
        tile.army = 0
        tile.isGeneral = False
        tile.player = -1
        tile.isMountain = True

    def set_tile_probably_moved(self, toTile: Tile, fromTile: Tile, fullFromDiffCovered = True, fullToDiffCovered = True, byPlayer = -1) -> bool:
        """
        Sets the tiles delta.armyMoveHeres appropriately based on the *DiffCovered params.
        Updates the delta.fromTile and delta.toTile.
        If either tile is not visible, corrects the armyDelta, unexplainedDelta, newOwner, etc in the delta.

        @param toTile:
        @param fromTile:
        @param fullFromDiffCovered: Whether you determined the movement accounts for the entirety of the from-tiles army delta diff, excluding it from any future calculations this turn.
        @param fullToDiffCovered: Whether you determined the movement accounts for the entirety of the to-tiles army delta diff, excluding it from any future calculations this turn.
        @param byPlayer: if not provided will be determined based on fromTile.delta.oldOwner. Provide this for moves from fog where oldOwner might be incorrect.
        @return:
        """
        if byPlayer == -1:
            byPlayer = fromTile.delta.oldOwner

        isMoveHalf = False

        logbook.info(f'MOVE {repr(fromTile)} -> {repr(toTile)} (fullFromDiffCovered {fullFromDiffCovered}, fullToDiffCovered {fullToDiffCovered})')
        self.army_moved_grid[fromTile.y][fromTile.x] = self.army_moved_grid[fromTile.y][fromTile.x] and not fullFromDiffCovered
        # if not self.USE_OLD_MOVEMENT_DETECTION:
        self._update_moved_here(fromTile, fromTile.delta.armyMovedHere and not fullFromDiffCovered)

        expectedDelta = self._get_expected_delta_amount_toward(fromTile, toTile)

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_double_fog_capture_emergence
        # (and Tests/test_Map.py::MapTests.test_should_use_capture_delta_for_stale_fog_source_owner):
        # a fog source whose remembered owner is contradicted by an observed
        # capture - destination visible, already owned by the explicitly
        # resolved mover, carrying a negative unexplained delta - cannot be
        # explained by the helper's sign-flipped +sent: that debits the fog
        # source the wrong way and leaves the destination at -2x. The
        # destination's signed delta is the truth here, so the negative sent
        # amount debits the fog source and explains the capture instead.
        if (
                not fromTile.visible
                and not fromTile.was_visible_last_turn()
                and toTile.visible
                and byPlayer >= 0
                and fromTile.delta.oldOwner != byPlayer
                and toTile.delta.oldOwner != byPlayer
                and toTile.player == byPlayer
                and toTile.delta.unexplainedDelta < 0
        ):
            logbook.info(
                f'OT_FOG_CAPTURE_DELTA from={fromTile} to={toTile} rememberedOwner={fromTile.delta.oldOwner} '
                f'mover={byPlayer} oldExpectedDelta={expectedDelta} newExpectedDelta={toTile.delta.unexplainedDelta}')
            expectedDelta = toTile.delta.unexplainedDelta

        # if not fromTile.was_visible_last_turn():  # 8485 failed (with other changes)
        # if not fromTile.visible and not fromTile.was_visible_last_turn(): # 8129 failed
        # if not fromTile.visible and fromTile.delta.oldOwner != self.player_index: # 5135 failed
        if not fromTile.visible:  #5095 failed (with other current changes), this is what it originally was
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_collision_backwards_into_fog:
            # when the fog deposit lands on OUR submitted move's destination, the
            # dest's residual unexplained is mutual-collision death, not evidence the
            # enemy deposited less - the enemy stack moved whatever it moved (full).
            # Picking the closer half-move fit here commits the bookkeeping to a fake
            # residual stack on the vacated source (13,9: b162 -> b81 -> tracker F v80).
            ownMoveDestCollision = (
                    self.last_player_index_submitted_move is not None
                    and self.last_player_index_submitted_move[1] is toTile
            )
            # Tests/test_Map.py::MapTests.test_generate_all_fog_island_border_capture_army_scenarios:
            # the sameOwnerMove/attackedFlippedTile/fogSourceOwnerMovedOut branches return the
            # delta in DEPOSIT sign (positive = armies sent). Comparing a deposit-signed
            # expectedDelta/halfDelta against a negative (combat-loss) unexplained is
            # apples-to-oranges and the half always "fits better" (e.g. |−9 − +5| < |−9 − +9|),
            # mass-selecting half-moves on any enemy capture from a lost-sight source
            # (pMap1: real 2,1 -> 3,1 became 2,1 -z> 3,1, source a10 -> a5D).
            # Only run the half-fit when both deltas carry the same sign.
            signsMatch = (expectedDelta > 0) == (toTile.delta.unexplainedDelta > 0)
            if expectedDelta != toTile.delta.unexplainedDelta and toTile.visible and fromTile.delta.oldOwner != self.player_index and not ownMoveDestCollision and signsMatch:
                halfDelta = self._get_expected_delta_amount_toward(fromTile, toTile, moveHalf=True)
                if abs(toTile.delta.unexplainedDelta - expectedDelta) > abs(toTile.delta.unexplainedDelta - halfDelta):
                    expectedDelta = halfDelta
                    isMoveHalf = True

            fromDelta = expectedDelta

            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_collision_backwards_into_fog:
            # the sameOwnerMove/attackedFlippedTile/fogSourceOwnerMovedOut branches of
            # _get_expected_delta_amount_toward return the DEST-side delta (positive deposit);
            # on an invisible source a positive value means its armies LEFT toward the dest,
            # so the source-side delta is the negation. Crediting it forward inflated the
            # vacated tile (13,9: b162 -> b243) and ArmyTracker minted a phantom tracker on it.
            if fromDelta > 0:
                fromDelta = -fromDelta

            fromTile.army += fromDelta
            if byPlayer != fromTile.delta.oldOwner and self.is_player_on_team_with(fromTile.delta.oldOwner, byPlayer) and fromDelta > 0:
                fromDelta = -fromDelta
            fromTile.delta.armyDelta = fromDelta

            isByPlayerFriendly = self.is_player_friendly(byPlayer)

            if fromTile.player != byPlayer and byPlayer >= 0 and not isByPlayerFriendly:
                if fromTile.player >= 0:
                    if fromTile.isCity:
                        self.players[fromTile.player].cities.remove(fromTile)
                    self.players[fromTile.player].tiles.remove(fromTile)
                if not fromTile.isGeneral:
                    fromTile.player = byPlayer
                byPlayerObj = self.players[byPlayer]
                byPlayerObj.tiles.append(fromTile)
                if fromTile.army > 0 and not self.is_player_friendly(fromTile.delta.oldOwner):
                    msg = f'fromTile was neutral/otherPlayer {fromTile.delta.oldOwner} with positive army {fromTile.army} in the fog. From->To: {repr(fromTile)} -> {repr(toTile)}'
                    if ENABLE_DEBUG_ASSERTS:
                        raise AssertionError(msg)
                    else:
                        logbook.error(msg)
                        fromTile.army = 0 - fromTile.army
                if fromTile.isUndiscoveredObstacle:
                    fromTile.isCity = True
                    fromTile.army = 1
                    fromTile.isMountain = False
                    if not fromTile.discovered:
                        fromTile.discovered = fullFromDiffCovered
                        fromTile.delta.discovered = fullFromDiffCovered
                    fromTile.isTempFogPrediction = not fullFromDiffCovered

                if fromTile.isCity and fromTile not in byPlayerObj.cities:
                    byPlayerObj.cities.append(fromTile)
                    # if self.is_army_bonus_turn:
                    #     fromTile.army += 1
                    # if self.is_city_bonus_turn:
                    #     fromTile.army += 1
            if not isByPlayerFriendly:
                self.set_fog_moved_from_army_incremented(fromTile, byPlayer, fromDelta)
        # else:
        #     halfDiff = fromTile.delta.oldArmy // 2
        #     if (expectedDelta == 0 - halfDiff or expectedDelta == halfDiff) and expectedDelta == 0 - fromTile.delta.unexplainedDelta and expectedDelta != 0:
        #         isMoveHalf = True

        # only say the army is completely covered if the confidence was high, otherwise we can have two armies move here from diff players
        self.army_moved_grid[toTile.y][toTile.x] = self.army_moved_grid[toTile.y][toTile.x] and not fullToDiffCovered
        # if not self.USE_OLD_MOVEMENT_DETECTION:
        self._update_moved_here(toTile, toTile.delta.armyMovedHere and not fullToDiffCovered)

        if not toTile.visible:
            toTile.army = toTile.army + expectedDelta
            toTile.delta.armyDelta += expectedDelta
            if toTile.army < 0:
                toTile.army = 0 - toTile.army
                toTile.player = byPlayer
                # toTile.delta.newOwner = byPlayer
                toTile.delta.newOwner = byPlayer
            if toTile.isUndiscoveredObstacle:
                toTile.isCity = True
                toTile.isTempFogPrediction = not fullFromDiffCovered
                # toTile.delta.unexplainedDelta = 0

        # prefer leaving enemy move froms, as they're harder for armytracker to track since it doesn't have the last move spelled out like it does for friendly moves.
        if toTile.delta.fromTile is None or toTile.delta.fromTile.delta.oldOwner != self.player_index:
            toTile.delta.fromTile = fromTile

        if fullFromDiffCovered:
            if fromTile.delta.gainedSight:
                if fromTile.delta.oldOwner == fromTile.player:
                    self._update_unexplained_delta(fromTile, fromTile.delta.unexplainedDelta - toTile.delta.unexplainedDelta)
                else:
                    self._update_unexplained_delta(fromTile, fromTile.delta.unexplainedDelta - toTile.delta.unexplainedDelta)
                self.set_fog_emergence(fromTile, armyEmerged=fromTile.delta.unexplainedDelta, byPlayer=fromTile.player)
            else:
                self._update_unexplained_delta(fromTile, 0)
        # TODO this elif SHOULD work, figure out why it isnt...
        # elif fromTile.was_visible_last_turn():
        #     expectedFromDelta = self._get_expected_delta_amount_from(fromTile, toTile)
        #     self._update_unexplained_delta(fromTile, fromTile.delta.unexplainedDelta - expectedFromDelta)

        if fullToDiffCovered:
            self._update_unexplained_delta(toTile, 0)
        else:
            self._update_unexplained_delta(toTile, toTile.delta.unexplainedDelta - expectedDelta)

            if toTile.delta.unexplainedDelta == 0:
                self._update_moved_here(toTile, False)

        fromTile.delta.toTile = toTile
        logbook.info(f'  done: {repr(fromTile)} -> {repr(toTile)}{"z" if isMoveHalf else ""}')

        return isMoveHalf

    def set_tile_moved(self, toTile: Tile, fromTile: Tile, fullFromDiffCovered = True, fullToDiffCovered = True, byPlayer=-1):
        """
        Only call this when you KNOW the tile moved to the dest location.

        Sets the tiles delta.armyMoveHeres appropriately based on the *DiffCovered params.
        Updates the delta.fromTile and delta.toTile.
        If either tile is not visible, corrects the armyDelta, unexplainedDelta, newOwner, etc in the delta.
        Sets the players last move.

        @param toTile:
        @param fromTile:
        @param fullFromDiffCovered: Whether you determined the movement accounts for the entirety of the from-tiles army delta diff, excluding it from any future calculations this turn.
        @param fullToDiffCovered: Whether you determined the movement accounts for the entirety of the to-tiles army delta diff, excluding it from any future calculations this turn.
        @param byPlayer: if not provided will be determined based on fromTile.delta.oldOwner. Provide this for moves from fog where oldOwner might be incorrect.
        @return:
        """

        if byPlayer == -1:
            byPlayer = fromTile.delta.oldOwner
        if byPlayer == -1:
            raise AssertionError(f'must supply a player for moves from fog with unknown ownership when setting definitely-moved. fromTile was neutral. fromTile {repr(fromTile)} -> toTile {repr(toTile)}')

        isMoveHalf = self.set_tile_probably_moved(
            toTile,
            fromTile,
            fullFromDiffCovered,
            fullToDiffCovered,
            byPlayer=byPlayer,
        )

        if byPlayer >= 0:
            movingPlayer = self.players[byPlayer]

            if toTile.delta.oldOwner != toTile.player and (toTile.player == byPlayer or not toTile.visible):
                movingPlayer.unexplainedTileDelta -= 1
                logbook.info(f'   captured a tile, dropping the player tileDelta from unexplained for capturer p{movingPlayer.index} ({movingPlayer.unexplainedTileDelta + 1}->{movingPlayer.unexplainedTileDelta}).')
                if toTile.delta.oldOwner != -1:
                    attackedPlayer = self.players[toTile.delta.oldOwner]
                    if movingPlayer.team != attackedPlayer.team:
                        armyAmt = fromTile.delta.armyDelta
                        armyAmt = max(0 - toTile.delta.oldArmy, armyAmt)
                        movingPlayer.knownScoreDelta += armyAmt
                        attackedPlayer.knownScoreDelta += armyAmt

                    attackedPlayer.unexplainedTileDelta += 1
                    logbook.info(f'   captured a tile, dropping the player tileDelta from unexplained for capturee p{attackedPlayer.index} ({attackedPlayer.unexplainedTileDelta - 1}->{attackedPlayer.unexplainedTileDelta}).')

            movingPlayer.last_move = (fromTile, toTile, isMoveHalf)

            # if not self.USE_OLD_MOVEMENT_DETECTION and not fromTile.visible:
            #     movementAmount = fromTile.delta.oldArmy - 1
            #     if movementAmount >
            #     fromTile.army = self.get_fog_moved_from_army_incremented(fromTile)
            #     if not toTile.visible:

    def _is_partial_army_movement_delta_match(self, source: Tile, dest: Tile):
        if source.delta.imperfectArmyDelta:
            if dest.delta.unexplainedDelta != 0:
                return True
            return False
        if dest.delta.imperfectArmyDelta:
            if source.delta.unexplainedDelta != 0:
                return True
            return False

        if self._move_would_violate_known_player_deltas(source, dest):
            return False

        deltaToDest = self._get_expected_delta_amount_toward(source, dest)
        if deltaToDest == dest.delta.unexplainedDelta:
            return True
        elif dest.delta.unexplainedDelta != 0 and deltaToDest != 0:
            return True
        return False

    def _is_exact_army_movement_delta_dest_match(self, source: Tile, dest: Tile):
        if source.delta.imperfectArmyDelta:
            return self._is_exact_lost_source_vision_movement_delta_match(source, dest)
        if dest.delta.imperfectArmyDelta:
            return self._is_exact_lost_dest_vision_movement_delta_match(source, dest)
        if self._move_would_violate_known_player_deltas(source, dest):
            return False

        deltaToDest = self._get_expected_delta_amount_toward(source, dest)
        if deltaToDest != dest.delta.unexplainedDelta:
            if (
                source.delta.unexplainedDelta < 0
                and dest.delta.unexplainedDelta > 0
                and abs(deltaToDest) == abs(dest.delta.unexplainedDelta)
                and source.delta.oldOwner != dest.delta.oldOwner
            ):
                return True
            return False

        return True

    def _is_exact_army_movement_delta_source_match(self, source: Tile, dest: Tile):
        if source.delta.imperfectArmyDelta:
            return self._is_exact_lost_source_vision_movement_delta_match(source, dest)
        if dest.delta.imperfectArmyDelta:
            return self._is_exact_lost_dest_vision_movement_delta_match(source, dest)
        if self._move_would_violate_known_player_deltas(source, dest):
            return False

        if not source.was_visible_last_turn() or not source.visible:
            return False

        deltaFromSource = self._get_expected_delta_amount_from(source, dest)
        if deltaFromSource != source.delta.unexplainedDelta:
            return False

        return True

    def _is_exact_army_movement_delta_all_match(self, source: Tile, dest: Tile):
        if not self._is_exact_army_movement_delta_dest_match(source, dest):
            return False

        if source.was_visible_last_turn() and source.visible:
            deltaFromSource = self._get_expected_delta_amount_from(source, dest)
            if deltaFromSource != source.delta.unexplainedDelta:
                return False

        return True

    def _is_exact_lost_source_vision_movement_delta_match(self, source: Tile, dest: Tile):
        """Detects if a move from a tile that we just lost vision of would have resulted in the exact dest delta."""
        if not source.delta.lostSight:
            return False
        if self._move_would_violate_known_player_deltas(source, dest):
            return False

        deltaToDest = self._get_expected_delta_amount_toward(source, dest)
        if deltaToDest == dest.delta.unexplainedDelta:
            return True

        deltaToDest = self._get_expected_delta_amount_toward(source, dest, moveHalf=True)
        if deltaToDest == dest.delta.unexplainedDelta:
            return True

        return False

    def _is_exact_lost_dest_vision_movement_delta_match(self, source: Tile, dest: Tile):
        """Detects if a move to a tile that we just lost vision of would have resulted in the exact dest delta."""
        if not dest.delta.lostSight:
            return False
        if self._move_would_violate_known_player_deltas(source, dest):
            return False

        deltaToDest = self._get_expected_delta_amount_toward(source, dest)
        if deltaToDest == dest.delta.unexplainedDelta:
            return True

        if not source.visible:
            deltaToDest = self._get_expected_delta_amount_toward(source, dest, moveHalf=True)
            if deltaToDest == dest.delta.unexplainedDelta:
                return True

        return False

    def _get_expected_delta_amount_toward(self, source: Tile, dest: Tile, moveHalf: bool = False) -> int:
        sameOwnerMove = source.delta.oldOwner == dest.delta.oldOwner and source.delta.oldOwner != -1  # and (dest.player == source.delta.oldOwner or dest.player != self.player_index)
        attackedFlippedTile = dest.delta.oldOwner != dest.player and source.delta.oldOwner != dest.player and dest.visible
        teamMateMove = source.delta.oldOwner != dest.delta.oldOwner and self.team_ids_by_player_index[source.delta.oldOwner] == self.team_ids_by_player_index[dest.delta.oldOwner]

        expectedDelta = self._get_expected_delta_amount_from(source, dest, moveHalf)


        bypassNeutFogSource = False
        if not source.visible:
            # how the fuck does this make sense
            sourceNeut = bypassNeutFogSource = source.player == -1
            # TODO does this need to get fancier with potential movers vs the dest owner...?
            # TODO try commenting this out...?
            sameOwnerMove = (sameOwnerMove or (sourceNeut and not source.delta.lostSight)) and dest.delta.oldOwner != -1
        elif moveHalf:
            raise AssertionError(f'cannot provide moveHalf directive for visible tile {str(source)}, visible tiles exclusively use tile deltas.')

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_collided_armies_into_fog
        # When a fog source's remembered owner IS the destination's new owner, the source's own
        # player made the capture: the army left the source tile, so the source delta must debit
        # it (a28 -> a1). Without this, an enemy stack capturing a neutral tile from fog fell
        # through to the unsigned return and credited the sent amount back onto the source
        # (a28 -> a55), after which ArmyTracker re-minted a phantom tracker on the vacated tile.
        fogSourceOwnerMovedOut = (
                not source.visible
                and source.delta.oldOwner >= 0
                and source.delta.oldOwner == dest.player
        )

        if sameOwnerMove or (attackedFlippedTile and not bypassNeutFogSource) or fogSourceOwnerMovedOut:
            return 0 - expectedDelta
        if teamMateMove:
            if not dest.isGeneral:
                if dest.delta.fromTile is not None and dest.delta.fromTile.delta.oldOwner == dest.player and source.player != dest.player:
                    # then ally moved at this tile with priority with us, and the other one won. Delta is purely 0-sourceDelta in that case.
                    return 0-expectedDelta
                # otherwise, the ally flipped the tile in their favor
                return 0 - (2 * dest.delta.oldArmy - expectedDelta)
            else:
                return 0 - expectedDelta

        return expectedDelta

    def _get_expected_delta_amount_from(self, source: Tile, dest: Tile, moveHalf: bool = False) -> int:
        expectedDelta = source.delta.unexplainedDelta

        if source.was_visible_last_turn() and source.delta.oldArmy + expectedDelta < 1:
            # then it is literally impossible for this tile to have vacated that much, so use destDelta instead.
            expectedDelta = dest.delta.unexplainedDelta
            if source.delta.oldArmy + expectedDelta < 1:
                # if still bad, ok then this is PROBABLY not the move that happened because in both cases it implies we moved more army than we had.
                expectedDelta = 1 - source.delta.oldArmy

        if not source.visible:
            if not source.delta.lostSight:
                expectedDelta = dest.delta.unexplainedDelta

            else:
                expectedDelta = 0 - (source.delta.oldArmy - 1)
                if moveHalf:
                    expectedDelta = 0 - source.delta.oldArmy // 2

        return expectedDelta

    def _apply_last_player_move(self, last_player_index_submitted_move: typing.Tuple[Tile, Tile, bool]) -> typing.Tuple[Tile, Tile, bool] | None:
        """
        Returns None if the player move was determined to have been dropped or completely killed with priority at the source tile before executing.
        Updates the source and dest tiles unexplained deltas, if both are zero then the move should have executed cleanly with no interferences.

        @param last_player_index_submitted_move:
        @return: None if move wasn't performed, else the move.
        """
        source: Tile
        dest: Tile
        move_half: bool

        source, dest, move_half = last_player_index_submitted_move

        # source.delta.imperfectArmyDelta = False
        # dest.delta.imperfectArmyDelta = False
        oldSourceMovedHere = source.delta.armyMovedHere
        oldDestMovedHere = dest.delta.armyMovedHere
        self._update_moved_here(source, False)
        self._update_moved_here(dest, False)

        logbook.info(
            f"    tile (last_player_index_submitted_move) probably moved from {str(source)} to {str(dest)} with move_half {move_half}")
        # don't use the delta getter function because that operates off of the observed delta instead of what
        #  we know we tried to do, which is how we calculate second and third party interference.
        expectedDestDelta = source.delta.oldArmy - 1
        if move_half:
            expectedDestDelta = source.delta.oldArmy // 2

        expectedSourceDelta = 0 - expectedDestDelta  # these should always match if no other army interferes.

        if dest.delta.oldOwner != self.player_index and dest.delta.oldOwner not in self.teammates:
            expectedDestDelta = 0 - expectedDestDelta
        elif dest.delta.oldOwner in self.teammates and not dest.isGeneral:
            expectedDestDelta = 0 - (dest.delta.oldArmy * 2 + expectedDestDelta)

        sourceWouldHaveCappedDest = dest.delta.oldOwner == self.player_index or (dest.delta.oldOwner in self.teammates and not dest.isGeneral) or dest.delta.oldArmy + expectedSourceDelta < 0

        if source.delta.unexplainedDelta == 0 and source.visible:
            if dest.delta.unexplainedDelta == 0 and dest.visible:
                logbook.error(
                    f'    map determined player DEFINITELY dropped move {str(last_player_index_submitted_move)}. Setting last move to none...')
                self.last_player_index_submitted_move = None
                self._update_moved_here(source, oldSourceMovedHere)
                self._update_moved_here(dest, oldDestMovedHere)
                return None
            else:
                logbook.error(
                    f'    map determined player PROBABLY dropped move {str(last_player_index_submitted_move)}, but the dest DID have an army delta, double check on this... Continuing in case this is 2v2 BS or something.')

        # ok, then probably we didn't drop a move.

        actualSrcDelta = source.delta.unexplainedDelta
        if source.delta.lostSight:
            actualSrcDelta = -1 - source.delta.oldArmy

        actualDestDelta = dest.delta.unexplainedDelta

        srcUnexpectedDelta = actualSrcDelta - expectedSourceDelta
        sourceDeltaMismatch = srcUnexpectedDelta != 0

        destUnexpectedDelta = actualDestDelta - expectedDestDelta
        # necessary for test_should_not_dupe_army_to_the_side_on_collision
        if dest.delta.oldOwner != dest.player and dest.player != self.player_index and dest.delta.oldOwner != self.player_index:
            # detect if collided on tile that wasn't ours, and we didnt win
            destUnexpectedDelta = (0 - actualDestDelta) - expectedDestDelta
        # elif dest.delta.oldOwner != dest.player and dest.player == self.player_index:
        #     # detect if collided on tile that wasn't ours, and we DID win.
        #     destUnexpectedDelta = 0 - destUnexpectedDelta

        hasDestDeltaMismatch = destUnexpectedDelta != 0

        sourceDefinitelyKilledWithPriority = not source.visible and not dest.visible and sourceWouldHaveCappedDest

        # check for mutual attack
        if (
            sourceDeltaMismatch
            and destUnexpectedDelta == srcUnexpectedDelta
            and dest.delta.oldOwner != self.player_index
            and dest.delta.oldOwner not in self.teammates
            and dest.delta.oldOwner != -1
        ):
            logbook.info(f'MOVE {str(last_player_index_submitted_move)} was mutual attack?')
            self.set_tile_moved(toTile=source, fromTile=dest, fullFromDiffCovered=True, fullToDiffCovered=True, byPlayer=dest.delta.oldOwner)
            if actualDestDelta <= expectedSourceDelta:
                logbook.info(f'   Mutual attack appears to have fully cancelled out our move, returning no move from us.')
                self.last_player_index_submitted_move = None
                self._update_moved_here(source, source.delta.unexplainedDelta != 0)
                self._update_moved_here(dest, dest.delta.unexplainedDelta != 0)
                return None

        sourceHasEnPriorityDeltasNearby = False
        for tile in source.movable:
            if (
                    tile != dest
                    and (tile.delta.unexplainedDelta != 0 or tile.delta.lostSight)
                    and tile.delta.oldOwner != self.player_index
            ):
                if MapBase.player_had_priority_over_other(tile.delta.oldOwner, self.player_index, self.turn):
                    sourceHasEnPriorityDeltasNearby = True

        destHasEnDeltasNearby = False
        for tile in dest.movable:
            if (
                    tile != source
                    and ((tile.delta.unexplainedDelta != 0 and not tile.delta.gainedSight) or not tile.visible)
                    #and (tile.delta.oldOwner != self.player_index or tile.delta.newOwner != self.player_index)
            ):
                destHasEnDeltasNearby = True

        if not sourceHasEnPriorityDeltasNearby and not destHasEnDeltasNearby:
            for tile in dest.movable:
                if (
                        tile != source
                        and tile.delta.gainedSight
                        and tile.player != -1  # does not fail any new tests on its own.
                        # and (tile.delta.gainedSight or (tile.delta.lostSight and self.is_player_friendly(tile.delta.oldOwner)))
                        # and (tile.delta.oldOwner != self.player_index or tile.delta.newOwner != self.player_index)
                ):
                    destHasEnDeltasNearby = True

        sourceWasCaptured = False
        sourceWasAttackedWithPriority = False
        # if sourceDeltaMismatch or source.player != self.player_index or (actualDestDelta == 0 and sourceHasEnPriorityDeltasNearby):
        if sourceDeltaMismatch or source.player != self.player_index or (hasDestDeltaMismatch and sourceHasEnPriorityDeltasNearby) or sourceDefinitelyKilledWithPriority:
            if sourceHasEnPriorityDeltasNearby:
                sourceWasAttackedWithPriority = True
                if source.player != self.player_index or not source.visible:
                    armyMovedToDest = True
                    logbook.info(
                        f'MOVE {str(last_player_index_submitted_move)} seems to have been captured with priority. Nuking our last move.')
                    if dest.delta.unexplainedDelta != 0:
                        logbook.error(
                            f'  ^ {str(last_player_index_submitted_move)} IS QUESTIONABLE THOUGH BECAUSE DEST DID HAVE AN UNEXPLAINED DIFF. NUKING ANYWAY.')
                    else:
                        armyMovedToDest = False

                    self._update_moved_here(source, True)
                    self._update_moved_here(dest, armyMovedToDest)
                    self.last_player_index_submitted_move = None
                    return None
                else:
                    if actualDestDelta == 0:
                        logbook.info(
                            f'MOVE {str(last_player_index_submitted_move)} seems to have been attacked with priority down to where we dont capture anything. Nuking our last move.')
                        self._update_moved_here(source, True)
                        self.last_player_index_submitted_move = None
                        return None

            elif source.player != self.player_index:
                if not source.visible and not dest.visible and dest.delta.oldArmy + expectedDestDelta >= 0:
                    # then we assume the army reached it with priority but since we didn't cap the tile we just don't see that it happened.
                    logbook.info(
                        f'MOVE {str(last_player_index_submitted_move)} was capped WITHOUT priority. Our move probably still executed though, as it would not have captured the dest tile.')

                    self._update_moved_here(source, True)
                    self._update_moved_here(dest, False)
                    return source, dest, move_half
                else:
                    logbook.info(
                        f'MOVE {str(last_player_index_submitted_move)} was capped WITHOUT priority..? Adding unexplained diff {srcUnexpectedDelta} based on actualSrcDelta {actualSrcDelta} - expectedSourceDelta {expectedSourceDelta}. Continuing with dest diff calc')
                    # self.unaccounted_tile_diffs[source] = srcUnexpectedDelta  # negative number

                    if not source.visible:
                        # we lost sight of our own moving tile
                        # TODO this might be wrong? idk
                        self._update_unexplained_delta(source, actualSrcDelta)
                        # this should be right
                        if dest.visible:
                            self._update_unexplained_delta(source, actualDestDelta - expectedDestDelta)
                    else:
                        self._update_unexplained_delta(source, actualSrcDelta)
                        if dest.visible:
                            self._update_unexplained_delta(source, srcUnexpectedDelta - actualDestDelta + expectedDestDelta)

                    self._update_moved_here(source, True)
                    # TODO this is wrong...? Need to account for the amount of dest delta we think made it...?
            else:
                # we can get here if the source tile was attacked with priority but not for full damage, OR if it was attacked without priority for non full damage...
                destArmyInterferedToo = False
                if not hasDestDeltaMismatch:
                    # then we almost certainly didn't have source attacked with priority.
                    logbook.warning(
                        f'MOVE {str(last_player_index_submitted_move)} ? src attacked for srcUnexpectedDelta {srcUnexpectedDelta} WITHOUT priority based on actualSrcDelta {actualSrcDelta} vs expectedSourceDelta {expectedSourceDelta}')
                elif destHasEnDeltasNearby:
                    armyMadeItToDest = dest.delta.unexplainedDelta
                    srcUnexpectedDelta = expectedDestDelta - armyMadeItToDest
                    if source.army == 0:
                        srcUnexpectedDelta -= 1  # enemy can attack us down to 0 without flipping the tile, special case this

                    logbook.warning(
                        f'MOVE {str(last_player_index_submitted_move)} ? src attacked for srcUnexpectedDelta {srcUnexpectedDelta} based on destDelta {dest.delta.unexplainedDelta} vs expectedDestDelta {expectedDestDelta}')
                else:
                    destArmyInterferedToo = True
                    # TODO what to do here?
                    logbook.warning(
                        f'???MOVE {str(last_player_index_submitted_move)} ? player had priority but we still had a dest delta as well as source delta...?')
                    self._update_moved_here(dest, True)

                self._update_unexplained_delta(source, srcUnexpectedDelta)  # negative number
                self._update_moved_here(source, True)
                if not destArmyInterferedToo:
                    # intentionally do nothing about the dest tile diff if we found a source tile diff, as it is really unlikely that both source and dest get interfered with on same turn.
                    # TODO could be wrong
                    self._update_unexplained_delta(dest, 0)
                    self.last_player_index_submitted_move = last_player_index_submitted_move
                    return source, dest, move_half
        else:
            # nothing happened, we moved the expected army off of source. Not unexplained.
            self._update_unexplained_delta(source, 0)

        consumedDeadAttacker = False
        if hasDestDeltaMismatch:
            if dest.delta.lostSight:
                # then we got attacked, possibly BY the dest tile.
                if dest.delta.oldArmy > source.delta.oldArmy - 1 and dest.delta.oldOwner != self.player_index:
                    # then dest could have attacked us.
                    self._update_moved_here(dest, True)
                    dest.delta.imperfectArmyDelta = True
            else:
                if destHasEnDeltasNearby:
                    self._update_unexplained_delta(dest, destUnexpectedDelta)
                    self._update_moved_here(dest, True)


                if sourceHasEnPriorityDeltasNearby:
                    logbook.info(
                        f'MOVE {str(last_player_index_submitted_move)} with expectedDestDelta {expectedDestDelta} likely collided with destUnexpectedDelta {destUnexpectedDelta} at dest OR SOURCE based on actualDestDelta {actualDestDelta}.')
                else:
                    logbook.info(
                        f'MOVE {str(last_player_index_submitted_move)} with expectedDestDelta {expectedDestDelta} likely collided with destUnexpectedDelta {destUnexpectedDelta} at DEST based on actualDestDelta {actualDestDelta}.')

                # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_recreate_annihilated_attacker_in_fog_on_move_collision
                # Our stack arrived short: an enemy army died colliding with the
                # move. The attacker's own -delta then stays unexplained and the
                # fog source scan reinterprets it as a retreat into fog (live
                # repro QUj_32tby t144: dead a43 pushed to 13,12 and tracked on).
                # An enemy tile adjacent to the move's source/dest whose
                # departure exactly equals the shortfall IS the dead attacker.
                # Record it as a REAL move into the endpoint it attacked (the move
                # happened; the armies just died in transit) so toTile/fromTile
                # attribution stays intact for tests and later scans -
                # Tests/test_Map.py::MapTests.test_generate_all_adjacent_army_scenarios
                # covers the pMap-mirror case (our 1,1->2,1 attack dying on the
                # enemy's departure edge must still attribute toTile=2,1).
                if destUnexpectedDelta < 0:
                    for hitTile in source.movable + dest.movable:
                        if (hitTile is not source and hitTile is not dest
                                and hitTile.delta.unexplainedDelta == destUnexpectedDelta
                                and hitTile.delta.oldOwner >= 0
                                and not self.is_player_on_team_with(hitTile.delta.oldOwner, self.player_index)):
                            # prefer the source endpoint: attackers hit our vacated tile far
                            # more often than they collide with the arriving stack at dest.
                            attackedTile = source if source in hitTile.movable else dest
                            logbook.info(
                                f'   enemy source {repr(hitTile)} matches collision delta {destUnexpectedDelta}: attacker died in the collision, recording move {hitTile}->{attackedTile}')
                            self.set_tile_moved(
                                attackedTile,
                                hitTile,
                                fullFromDiffCovered=True,
                                fullToDiffCovered=False,
                                byPlayer=hitTile.delta.oldOwner)
                            consumedDeadAttacker = True
                            break

                # TODO this might need to also happen when lost sight, but idk how to get the right delta...? Repro...?
                if sourceHasEnPriorityDeltasNearby:
                    # the source tile could have been attacked for non-lethal damage BEFORE the move was made to target.
                    self._update_unexplained_delta(source, destUnexpectedDelta)
                    if dest.delta.oldOwner != self.player_index:
                        self._update_unexplained_delta(source, 0 - destUnexpectedDelta)
                    source.delta.imperfectArmyDelta = destHasEnDeltasNearby
                    self._update_moved_here(source, True)
                elif not destHasEnDeltasNearby:

                    if destUnexpectedDelta != 0:
                        self._update_moved_here(dest, True)
        else:
            logbook.info(
                f'!MOVE {str(last_player_index_submitted_move)} made it to dest with no issues, moving army.\r\n    expectedDestDelta {expectedDestDelta}, actualDestDelta {actualDestDelta}, expectedSourceDelta {expectedSourceDelta}, actualSrcDelta {actualSrcDelta}, sourceWasAttackedWithPriority {sourceWasAttackedWithPriority}, sourceWasCaptured {sourceWasCaptured}')
            self._update_unexplained_delta(dest, 0)
            # skip.add(dest)  # might not need this at alll.....? TODO ??

        # Tests/test_Map.py::MapTests.test_generate_all_out_of_fog_collision_army_scenarios:
        # when we consumed a dead attacker's departure above, the enemy move's
        # bookkeeping correctly zeroed the dest's residual unexplained - but that
        # also makes the "nothing happened" check below see unexplained==0 with
        # actualDestDelta==0 and nuke OUR move, even though the consumed attack
        # itself is proof our stack collided at dest (9v9 mutual annihilation
        # left our real 0,1->1,1 with toTile=None).
        if actualDestDelta == 0 and dest.delta.unexplainedDelta == 0 and not consumedDeadAttacker:
            # then the move DEFINITELY didn't happen / was captured
            self.last_player_index_submitted_move = None
            return None

        self.last_player_index_submitted_move = last_player_index_submitted_move
        return source, dest, move_half

    def execute_definite_fog_island_capture(self, tileLost: Tile, killedByTile: Tile):
        # print(str(tile.army) + " : " + str(candidateTile.army))
        if killedByTile.visible:
            if tileLost.army + killedByTile.delta.armyDelta < -1 and killedByTile.player != -1:
                tileLost.player = killedByTile.player
                tileLost.delta.newOwner = killedByTile.player
                oldArmy = tileLost.army
                tileLost.army = 0 - killedByTile.delta.armyDelta - tileLost.army
                # THIS HANDLED EXTERNAL IN THE UPDATE LOOP, AFTER THIS LOGIC HAPPENS
                # if tile.isCity and isCityBonusTurn:
                #     tile.army += 1
                # if isArmyBonusTurn:
                #     tile.army += 1
                logbook.info(f" (islandFog 1) tile {str(tileLost)} army from {oldArmy} to {tileLost.army}")
                return 100
        elif tileLost.army - killedByTile.army < -1 and killedByTile.player != -1:
            tileLost.player = killedByTile.player
            tileLost.delta.newOwner = killedByTile.player
            oldArmy = tileLost.army
            tileLost.army = killedByTile.army - tileLost.army - 1
            oldCandArmy = killedByTile.army
            killedByTile.army = 1
            # THIS HANDLED EXTERNAL IN THE UPDATE LOOP, AFTER THIS LOGIC HAPPENS
            # if candidateTile.isCity and isCityBonusTurn:
            #     candidateTile.army += 1
            # if isArmyBonusTurn:
            #     candidateTile.army += 1
            logbook.info(f" (islandFog 2) tile {str(tileLost)} army from {oldArmy} to {tileLost.army}")
            logbook.info(
                f" (islandFog 2) candTile {killedByTile.toString()} army from {oldCandArmy} to {killedByTile.army}")
            return 100
        return -100

    def detect_movement_and_populate_unexplained_diffs(self):
        possibleMovesDict: typing.Dict[Tile, typing.List[Tile]] = {}

        self.unexplained_deltas = {}
        self.moved_here_set = set()
        deltaTilesWhereAllVisible = set()
        candidateMoves: typing.List[typing.Tuple[int, Tile, Tile]] = []

        enPlayers = [i for i in range(len(self.players)) if self.players[i].team != self.friendly_team]

        for t in self.get_all_tiles():
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
            # tiles bulk-transferred to a capturer carry only the capture's halving/fog-prediction
            # delta; treating each as an unexplained emergence/move source reconstructs dozens of
            # fake moves out of the transfer and runs fog-source pathing per tile. Zero their deltas
            # the same way _normalize_general_trade_deltas does for mutual trades. The
            # oldOwner == newOwner guard keeps the repaired-tile check inert if a stale entry's tile
            # flips again to a real third-party owner before the set is consumed; the gainedSight +
            # owner-flip-to-capturer check catches transferred tiles the fog repair never touched
            # (our view map mispredicted their pre-capture owner), which is also how transfers to an
            # ENEMY capturer get caught. A real same-turn fight inside the victim's land looks
            # identical, but the tile flip itself is still recorded - only the delta story is masked,
            # the same tradeoff _normalize_general_trade_deltas already accepts.
            if ((t in self._capture_transfer_tiles
                    and t.delta.newOwner == t.delta.oldOwner)
                    or (t.delta.gainedSight
                        and t.delta.newOwner != t.delta.oldOwner
                        and t.delta.newOwner in self._player_capturers_since_last_update)):
                t.delta.unexplainedDelta = 0
                t.delta.armyMovedHere = False
                continue
            if t.delta.armyMovedHere:
                self.moved_here_set.add(t)
            if t.delta.unexplainedDelta == 0:
                continue
            if not t.visible:
                continue
            # invalid due to swamps..?
            if t.player == -1:
                continue
            self.unexplained_deltas[t] = t.delta.unexplainedDelta
            allVis = True
            for mv in t.movable:
                exclusiveMvPlayers = enPlayers
                if not mv.visible:
                    allVis = False
                if not mv.was_visible_last_turn():
                    allVis = False
                else:
                    exclusiveMvPlayers = [mv.delta.oldOwner]
                for exclusiveMvPlayer in exclusiveMvPlayers:
                    candidateMoves.append((exclusiveMvPlayer, mv, t))

                if t.was_visible_last_turn() and t.delta.oldOwner != -1:
                    candidateMoves.append((t.delta.oldOwner, t, mv))

        # consumed above; capture transfers older than this update are no longer relevant.
        self._capture_transfer_tiles.clear()
        self._player_capturers_since_last_update.clear()

        # self._brute_force_movement(candidateMoves)

        for player in self.players:
            player.last_move = None

        if self.generals[self.player_index] is None or self.generals[self.player_index].player != self.player_index:
            # we are dead
            return

        for player in self.players:
            logbook.info(f'p{player.index} - unexplainedTileDelta {player.unexplainedTileDelta}, tileDelta {player.tileDelta}')

        # TODO debugging only
        logbook.info(f'Tiles with diffs pre-own: {str([str(t) for t in self.unexplained_deltas.keys()])}')
        logbook.info(f'Tiles with MovedHere pre-own: {str([str(t) for t in self.moved_here_set])}')

        # TRY OWN MOVE FIRST
        # Tests: Tests/test_GeneralTrade.py - when WE are one of the traded
        # players, our submitted move was consumed by the atomic swap, not
        # executed as a normal attack; running it through
        # _apply_last_player_move would treat the transferred source tile as
        # lost/killed and fabricate emergence diffs. An uninvolved player's
        # own submitted move still resolves normally.
        skipOwnMove = self.player_index in self.traded_players_this_turn
        if self.last_player_index_submitted_move is not None and not skipOwnMove:
            # check for dropped moves and apply the tile diffs from the players move ahead of time to more easily recognize other players moves.
            lastExecutedMove = self._apply_last_player_move(self.last_player_index_submitted_move)
            if lastExecutedMove is not None:
                src, dest, _ = lastExecutedMove
                self.set_tile_moved(
                    dest,
                    src,
                    fullFromDiffCovered=not src.delta.armyMovedHere,
                    fullToDiffCovered=not dest.delta.armyMovedHere,
                    byPlayer=self.player_index)
                # UnitTests/test_FlowLeafSplitOptions.py::FlowLeafSplitOptionsTests.test_ordered_leaf_split_round_trips_and_advances_only_the_executed_head:
                # set_tile_moved updates deltas but infers full sends for visible sources.
                # Keep the exact flag validated against our submitted move instead.
                self.players[self.player_index].last_move = lastExecutedMove

        skipCapturedPlayers: typing.List[int] = []
        for p in self.players:
            if p.dead and p.capturedBy is not None:
                skipCapturedPlayers.append(p.index)

        # Tests: Tests/test_GeneralTrade.py - the traded players' bulk transfer
        # is fully explained by the swap (normalized in
        # _normalize_general_trade_deltas); exclude them from capture/move
        # inference like eliminated players, while still running the scans for
        # any unrelated third-party moves this turn.
        if self.traded_players_this_turn:
            skipCapturedPlayers.extend(self.traded_players_this_turn)
            self.players[self.general_trade.player].unexplainedTileDelta = 0
            self.players[self.general_trade.opponent].unexplainedTileDelta = 0

        attempt = 0
        numRuns = 1
        # numRuns = 4 # TODO !!!!
        noChangesFound = False
        while attempt < numRuns and not noChangesFound:
            attempt += 1
            startingUnexplained = self.unexplained_deltas.copy()
            self.run_positive_delta_movement_scan(skipCapturedPlayers, possibleMovesDict, allowFogSource=False)

            self.run_attacked_tile_movement_scan(skipCapturedPlayers, possibleMovesDict, allowFogSource=False)

            self.run_positive_delta_movement_scan(skipCapturedPlayers, possibleMovesDict, allowFogSource=True)

            self.run_movement_into_fog_scan(skipCapturedPlayers, possibleMovesDict)

            self.run_attacked_tile_movement_scan(skipCapturedPlayers, possibleMovesDict, allowFogSource=True)

            self.run_island_vision_loss_scan(possibleMovesDict)

            noChangesFound = True
            if len(startingUnexplained) != len(self.unexplained_deltas):
                noChangesFound = False
                continue

            for tile, unexpDelta in startingUnexplained.items():
                if self.unexplained_deltas.get(tile, None) != unexpDelta:
                    noChangesFound = False
                    break

        # TODO for debugging only
        logbook.info(f'Tiles with diffs at end: {str([str(t) for t in self.unexplained_deltas.keys() if self.unexplained_deltas[t] != 0])}')
        logbook.info(f'Tiles with MovedHere at end: {str([str(t) for t in self.moved_here_set])}')

        for t in self.unexplained_deltas.keys():
            if t.delta.unexplainedDelta == 0:
                continue
            if not t.visible:
                continue
            if t.player == -1:
                continue
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_stall_on_emergence_pathing_after_player_capture -
            # emergences describe armies appearing out of the fog. A delta on one of OUR OWN
            # tiles is accounting noise (we see every tile we own; e.g. halving error on land a
            # capture just transferred to us), never an emergence - and running enemy-style
            # emergence/gen-position machinery on our own player is meaningless and warned.
            if t.player == self.player_index:
                continue
            if t in self.army_emergences:
                continue

            self.army_emergences[t] = (t.delta.unexplainedDelta, t.player)
            logbook.info(f'unexplained emergence {repr(t)} of {t.delta.unexplainedDelta}')

        return

    def _get_known_neutral_damage_from_last_move(self) -> int:
        """
        Tests/test_CityRoundDecisions.py::test_should_not_invent_enemy_cities_or_force_all_in_while_chipping_neutral_city

        Returns the army we KNOW we spent attacking a neutral tile with our submitted
        move last update (neutral-city chip or capture). This loss is not a fight
        with an opponent, so calculate_player_deltas subtracts it from
        friendlyFightDelta before deriving the score-based realEnemyCities.
        Returns 0 when the submitted move is missing, not an attack on a neutral
        tile, or inconsistent with this update's raw deltas (stale reference):
        the destination must be adjacent to the source, the source's actual army
        must match oldArmy + expectedDelta - sent, and the destination's outcome
        must exactly match what the sent army would do (full neutral capture leaves
        sent - oldArmy plus the newly-captured city's own bonus tick; a partial
        chip must have dealt exactly sentArmy damage).

        @return: neutral army paid by our submitted move, or 0.
        """
        if self.last_player_index_submitted_move is None:
            return 0
        source, dest, moveHalf = self.last_player_index_submitted_move
        # obviously-friendly or obviously-irrelevant moves skip the dump entirely.
        if source.delta.oldOwner != self.player_index or dest.delta.oldOwner != -1:
            return 0
        logbook.info(
            f'CITY_COUNT neutral-damage check move {source} -> {dest} half={moveHalf} '
            f'srcVis={source.visible} dstVis={dest.visible} srcGained={source.delta.gainedSight} '
            f'dstGained={dest.delta.gainedSight} srcOldOwner={source.delta.oldOwner} '
            f'dstOldOwner={dest.delta.oldOwner} srcOldArmy={source.delta.oldArmy} srcExp={source.delta.expectedDelta} '
            f'dstOldArmy={dest.delta.oldArmy} dstPlayer={dest.player} dstArmy={dest.army}')
        if not source.visible or not dest.visible:
            return 0
        if source.delta.gainedSight or dest.delta.gainedSight:
            return 0
        if dest not in source.movable:
            logbook.info(
                f'CITY_COUNT neutral-damage check: submitted move {source} -> {dest} '
                f'is not adjacent, ignoring stale reference')
            return 0

        sentArmy = source.delta.oldArmy - 1
        if moveHalf:
            sentArmy = source.delta.oldArmy // 2
        if sentArmy <= 0:
            return 0

        # stale-move guard: source expected delta already accounts for its bonus
        # increments, so the actual army must match it exactly after the send.
        expectedSourceArmy = source.delta.oldArmy + source.delta.expectedDelta - sentArmy
        if source.army != expectedSourceArmy:
            logbook.info(
                f'CITY_COUNT neutral-damage check: submitted move {source} -> {dest} '
                f'looks stale (source army {source.army} vs expected {expectedSourceArmy}), ignoring')
            return 0

        if dest.player == self.player_index:
            # captured: we must have overwhelmed the neutral army (oldArmy < sent),
            # and the remainder should be sent - oldArmy plus the newly-owned
            # city's own bonus tick on a city bonus turn.
            if dest.delta.oldArmy >= sentArmy:
                return 0
            expectedDestArmy = sentArmy - dest.delta.oldArmy
            # new owned tiles get the army bonus increment; the newly-owned city
            # gets its city tick; swamps drain on city bonus turns.
            if self.is_army_bonus_turn and not dest.isDesert:
                expectedDestArmy += 1
            if dest.isCity and self.is_city_bonus_turn:
                expectedDestArmy += 1
            if dest.isSwamp and self.is_city_bonus_turn:
                expectedDestArmy -= 1
            if dest.army != expectedDestArmy:
                logbook.info(
                    f'CITY_COUNT neutral-damage check: capture of {dest} leaves {dest.army} '
                    f'vs expected {expectedDestArmy}, ignoring')
                return 0
            return dest.delta.oldArmy
        if dest.player == -1:
            # still neutral: a chip must have dealt exactly sentArmy damage.
            damage = dest.delta.oldArmy - dest.army
            if damage != sentArmy:
                logbook.info(
                    f'CITY_COUNT neutral-damage check: chip on {dest} dealt {damage} '
                    f'vs sent {sentArmy}, ignoring')
                return 0
            return damage
        return 0

    def calculate_player_deltas(self):
        """
        Computes per-team expected-vs-actual score deltas for this update and resyncs each enemy
        team's tracked cityCount (newCityCount) toward the score-derived estimate realEnemyCities
        when it looks sane, then walks team members' cityCount toward newCityCount one at a time.
        See the comment on the is_city_bonus_turn block for why realEnemyCities is only trusted
        within a small bound (capture-inflated score deltas caused the 'INFINITE LOOPED IN TEAM
        CITY HANDLER' crash; repro in UnitTests/test_fix_city_count_loop.py).

        @return: None
        """
        myPlayer = self.players[self.player_index]

        lastScores = self.scoreHistory[1]
        if lastScores is None:
            logbook.info("no last scores?????")
            return

        expectedFriendlyDelta = 0

        for city in myPlayer.cities:
            if city.player != myPlayer.index:
                logbook.info(f'CITY_COUNT player mismatch, decrementing p{myPlayer.index} cities (was {myPlayer.cityCount}) due to {city} not being owned by that player...')
                myPlayer.cityCount -= 1
                if city.player == -1:
                    continue

                logbook.info(f'CITY_COUNT ^, incrementing p{city.player} cities (was {self.players[city.player].cityCount}) due to {city} now being owned by that player...')
                self.players[city.player].cityCount = self.players[city.player].lastCityCount + 1

        if self.is_army_bonus_turn:
            expectedFriendlyDelta += myPlayer.tileCount - len(myPlayer.deserts)
        if self.is_city_bonus_turn:
            expectedFriendlyDelta += myPlayer.cityCount - len(myPlayer.swamps) - myPlayer.lostSwamps

        actualMeDelta = myPlayer.score - lastScores[myPlayer.index].total
        actualFriendlyDelta = actualMeDelta

        if self.is_2v2:
            for teammate in self.teammates:
                teammatePlayer = self.players[teammate]
                if teammatePlayer.dead:
                    continue

                for city in teammatePlayer.cities:
                    if city.player != teammatePlayer.index:
                        logbook.info(f'CITY_COUNT teammate mismatch, decrementing p{teammatePlayer.index} cities (was {teammatePlayer.cityCount}) due to {city} not being owned by that player...')
                        teammatePlayer.cityCount -= 1
                        if city.player == -1:
                            continue

                        logbook.info(f'CITY_COUNT ^, incrementing p{city.player} cities (was {self.players[city.player].cityCount}) due to {city} now being owned by that player...')
                        self.players[city.player].cityCount = self.players[city.player].lastCityCount + 1

                if self.is_army_bonus_turn:
                    expectedFriendlyDelta += teammatePlayer.tileCount - len(teammatePlayer.deserts)
                if self.is_city_bonus_turn:
                    expectedFriendlyDelta += teammatePlayer.cityCount - len(teammatePlayer.swamps) - teammatePlayer.lostSwamps

                actualFriendlyDelta += teammatePlayer.score - lastScores[teammatePlayer.index].total

        friendlyFightDelta = expectedFriendlyDelta - actualFriendlyDelta

        # Tests/test_CityRoundDecisions.py::test_should_not_invent_enemy_cities_or_force_all_in_while_chipping_neutral_city
        # Army we verifiably spent attacking NEUTRAL tiles last turn (chipping or
        # capturing a neutral city) is not a fight with an opponent; excluding it
        # keeps realEnemyCities below from inventing enemy cities off our own
        # neutral spend (the live TtVz86M3i t132 count inflated enemy cities 1->5).
        friendlyFightDelta -= self._get_known_neutral_damage_from_last_move()

        logbook.info(f"myPlayer score {myPlayer.score}, lastScores myPlayer total {lastScores[myPlayer.index].total}, friendlyFightDelta {friendlyFightDelta} based on expectedFriendlyDelta {expectedFriendlyDelta} actualFriendlyDelta {actualFriendlyDelta}")

        teams = [i for i in range(len(self.players))]

        if self.teams is not None:
            teams = self.teams

        teamDict = {}

        for pIndex, teamIndex in enumerate(teams):
            if teamIndex == -1:
                continue
            teamList = teamDict.get(teamIndex, [])
            if len(teamList) == 0:
                teamDict[teamIndex] = teamList
            teamList.append(pIndex)

        for teamIndex, teamList in teamDict.items():
            teamCurrentCities = 0
            actualEnemyTeamDelta = 0
            expectedEnemyTeamDelta = 0
            teamCityCount = 0
            teamAlive = False
            for playerIndex in teamList:
                teamPlayer = self.players[playerIndex]

                if teamPlayer.dead:
                    teamPlayer.expectedScoreDelta = 0
                    teamPlayer.actualScoreDelta = 0
                    teamPlayer.cityCount = 0
                    teamPlayer.unexplainedTileDelta = 0
                    continue

                teamAlive = True

                if len(teamPlayer.cities) + 1 != teamPlayer.cityCount and self.is_player_on_team_with(self.player_index, playerIndex):
                    logbook.error(f'CITY_COUNT - team corrective???? player {teamPlayer.index} - len(teamPlayer.cities) {len(teamPlayer.cities)} != teamPlayer.cityCount {teamPlayer.cityCount} ???')
                    teamPlayer.cityCount = len(teamPlayer.cities) + 1

                expectedEnemyDelta = 0
                if self.is_army_bonus_turn:
                    expectedEnemyDelta += teamPlayer.tileCount - len(teamPlayer.deserts)
                if self.is_city_bonus_turn:
                    expectedEnemyDelta += teamPlayer.cityCount
                    expectedEnemyDelta -= len(teamPlayer.swamps) + teamPlayer.lostSwamps

                logbook.info(
                    f'teamPlayer score {teamPlayer.score}, lastScores teamPlayer total {lastScores[teamPlayer.index].total}')

                teamPlayer.actualScoreDelta = teamPlayer.score - lastScores[teamPlayer.index].total
                teamPlayer.expectedScoreDelta = expectedEnemyDelta
                teamPlayer.knownScoreDelta += expectedEnemyDelta
                expectedEnemyTeamDelta += expectedEnemyDelta

                # potentialEnemyCities = teamPlayer.actualScoreDelta - teamPlayer.

                actualEnemyTeamDelta += teamPlayer.actualScoreDelta

                teamCurrentCities += teamPlayer.cityCount
                teamCityCount += teamPlayer.cityCount

            if not teamAlive:
                continue

            newCityCount = teamCityCount
            if not self.use_basic_city_counter:
                # if NOT 1v1 we use the outer, dumber city count calculation that works reliably for FFA.
                # in a 1v1, if we lost army, then opponent also lost equal army (unless we just took a neutral tile)
                # this means we can still calculate city counts, even when fights are ongoing and both players are losing army
                # so we get the amount of unexpected delta on our player, and add that to actual opponent delta, and get the opponents city count

                realEnemyCities = actualEnemyTeamDelta + friendlyFightDelta - expectedEnemyTeamDelta + teamCurrentCities
                cityDifference = realEnemyCities - teamCurrentCities

                logbook.info(f'team{teamIndex} realEnemyCities {realEnemyCities} based on actualEnemyTeamDelta {actualEnemyTeamDelta}, friendlyFightDelta {friendlyFightDelta} (teamCurrentCities {teamCurrentCities}, expectedEnemyTeamDelta {expectedEnemyTeamDelta}, cityDifference {cityDifference})')

                if cityDifference <= -4:
                    if cityDifference <= -20:
                        # then opp just took a neutral city
                        newCityCount += 1
                    logbook.info(f"set team {teamIndex} cityCount += 1 to {newCityCount} because it appears they just took a city based on realEnemyCities {realEnemyCities}.")
                elif cityDifference >= 3:
                    # if cityDifference >= 16:
                        # then our player just took a neutral city, noop?
                    logbook.info(
                        f"WE just took a city? enemy team cityDifference {cityDifference} > 30 should only happen when we just took a city because of the effect on tiledelta. Ignoring realEnemyCities {realEnemyCities} this turn, realEnemyCities {realEnemyCities} >= 30 and actualEnemyTeamDelta {actualEnemyTeamDelta} < -30")

                if self.is_city_bonus_turn and realEnemyCities != teamCurrentCities and realEnemyCities > 0:
                    # UnitTests/test_fix_city_count_loop.py
                    #   CityCountLoopFixTests.test_calculate_player_deltas__enemy_capture_score_inflation_does_not_runaway
                    #   CityCountLoopFixTests.test_calculate_player_deltas__enemy_capture_score_inflation_does_not_runaway_decrement
                    # realEnemyCities is derived from the enemy team's SCORE delta, which includes non-city
                    # score events: most notably the army/tile windfall when they capture another player
                    # (664 and 231 in the live FFA crashes). friendlyFightDelta only measures OUR
                    # unexplained delta, so it stays 0 on an enemy-vs-enemy capture, and the old
                    # `or friendlyFightDelta == 0` clause let that inflated value overwrite newCityCount.
                    # The +/-1 corrective loops below then ran to their 100-iteration cap and raised
                    # 'INFINITE LOOPED IN TEAM CITY HANDLER'. A large diff is never a legitimate
                    # single-turn city change: a neutral city capture shows up as a score DROP handled
                    # by the cityDifference <= -20 branch above, and a captured player's cities are
                    # credited separately by handle_player_capture. So realEnemyCities is only trusted
                    # within the small-diff bound.
                    if abs(realEnemyCities - teamCurrentCities) < 6:
                        newCityCount = realEnemyCities
                        logbook.info(
                            f"want to set team {teamIndex} cityCount to {newCityCount}. "
                            f"\nexpectedFriendlyDelta {expectedFriendlyDelta}, actualFriendlyDelta {actualFriendlyDelta},"
                            f"\nexpectedEnemyTeamDelta {expectedEnemyTeamDelta}, actualEnemyTeamDelta {actualEnemyTeamDelta},"
                            f"\nfrFightDelta {friendlyFightDelta} results in realEnemyCities {realEnemyCities} vs teamCurrentCities {teamCurrentCities}")
                    elif friendlyFightDelta != 0:
                        logbook.info(
                            f"WAITING to set team {teamIndex} cityCount to {newCityCount} due to friendly fight delta {friendlyFightDelta} making things questionable..."
                            f"\nexpectedFriendlyDelta {expectedFriendlyDelta}, actualFriendlyDelta {actualFriendlyDelta},"
                            f"\nexpectedEnemyTeamDelta {expectedEnemyTeamDelta}, actualEnemyTeamDelta {actualEnemyTeamDelta},"
                            f"\nfrFightDelta {friendlyFightDelta} results in realEnemyCities {realEnemyCities} vs teamCurrentCities {teamCurrentCities}")
                    else:
                        logbook.info(
                            f"IGNORING team {teamIndex} realEnemyCities {realEnemyCities} vs teamCurrentCities {teamCurrentCities}: "
                            f"diff {realEnemyCities - teamCurrentCities} is too large to be a real city count change "
                            f"despite friendlyFightDelta == 0; usually means an enemy captured another player "
                            f"this turn and the score delta is inflated by the victim's transferred army/tiles."
                            f"\nexpectedFriendlyDelta {expectedFriendlyDelta}, actualFriendlyDelta {actualFriendlyDelta},"
                            f"\nexpectedEnemyTeamDelta {expectedEnemyTeamDelta}, actualEnemyTeamDelta {actualEnemyTeamDelta},"
                            f"\nfrFightDelta {friendlyFightDelta}")

            logbook.info(f'cities for team {teamIndex}, as {newCityCount} vs current {teamCurrentCities}?')

            if self.player_index in teamList:
                # we have perfect info of our own cities
                continue

            # if self.remainingPlayers > 2 and self.is_2v2 and newCityCount - teamCurrentCities > 5 and teamCurrentCities > 1:
            #     logbook.info(f'miscounting cities for team {teamIndex}, as {newCityCount} vs current {teamCurrentCities}? ignoring')
            #     continue
            # if friendlyFightDelta == 0 or self.remainingPlayers == 2:
            logbook.info(f'Trying to make cities for team {teamIndex} match {newCityCount} vs current {teamCurrentCities}?')
            sum = 0
            for playerIndex in teamList:
                teamPlayer = self.players[playerIndex]
                if teamPlayer.dead:
                    continue
                sum += teamPlayer.cityCount
            iter = 0
            while sum < newCityCount and iter < 100:
                iter += 1
                for playerIndex in teamList:
                    teamPlayer = self.players[playerIndex]
                    if teamPlayer.dead:
                        continue
                    teamPlayer.cityCount += 1
                    teamPlayer.cityGainedTurn = self.turn
                    logbook.info(f'CITY_COUNT team ++ Incrementing p{playerIndex} cities by 1 from {teamPlayer.cityCount - 1} to {teamPlayer.cityCount}')
                    sum += 1
                    if sum >= newCityCount:
                        break

            while sum > newCityCount and iter < 100:
                iter += 1
                for playerIndex in teamList:
                    teamPlayer = self.players[playerIndex]
                    if teamPlayer.dead:
                        continue
                    teamPlayer.cityCount -= 1
                    teamPlayer.cityLostTurn = self.turn
                    logbook.info(f'CITY_COUNT team -- Decrementing p{playerIndex} cities by 1 from {teamPlayer.cityCount + 1} to {teamPlayer.cityCount}')
                    sum -= 1
                    if sum <= newCityCount:
                        break

            if iter > 98:
                logbook.error('INFINITE LOOPED IN TEAM CITY HANDLER')
                raise AssertionError('INFINITE LOOPED IN TEAM CITY HANDLER')

        for player in self.players:
            playerDeltaDiff = player.actualScoreDelta - player.knownScoreDelta
            if playerDeltaDiff < 0:
                # either they're fighting someone, attacking a neutral city, attacking neutral tiles, or someone captured one of their cities.
                # first try whoever they were fighting last turn if any:
                if player.fighting_with_player >= 0:
                    teamPlayer = self.players[player.fighting_with_player]
                    otherPlayerDeltaDiff = teamPlayer.actualScoreDelta - teamPlayer.expectedScoreDelta
                    if otherPlayerDeltaDiff == playerDeltaDiff:
                        # already set to the right player, leave it alone
                        continue
                    elif otherPlayerDeltaDiff < 0:
                        # not as sure, here, but LIKELY still fighting the same player.
                        continue

                for teamPlayer in self.players:
                    if teamPlayer == player:
                        continue
                    otherPlayerDeltaDiff = teamPlayer.actualScoreDelta - teamPlayer.expectedScoreDelta
                    # if self.is_2v2 and self.teammates[player.index] == self.teammates[teamPlayer.index]:
                    #     teamPlayer = 0 - teamPlayer.expectedScoreDelta
                    if otherPlayerDeltaDiff == playerDeltaDiff:
                        # then these two are probably fighting each other!?!?!?!?
                        teamPlayer.fighting_with_player = player.index
                        player.fighting_with_player = teamPlayer.index
            elif player.knownScoreDelta == player.expectedScoreDelta:
                player.fighting_with_player = -1

    def _move_would_violate_known_player_deltas(self, source: Tile, dest: Tile):
        knowSourceOwner = source.was_visible_last_turn() or (self.remainingPlayers == 2 and source.discovered and source.player >= 0)
        wouldCapture = source.delta.oldArmy > dest.delta.oldArmy - 1 and not self.is_player_on_team_with(source.delta.oldOwner, dest.delta.oldOwner)
        wouldCapture = wouldCapture or (self.is_player_on_team_with(source.delta.oldOwner, dest.delta.oldOwner) and source.delta.oldOwner != dest.delta.oldOwner)

        if knowSourceOwner:
            sourceOwner = self.players[source.delta.oldOwner]
            if source.delta.gainedSight:
                sourceOwner = self.players[source.player]
            knowDestOwner = dest.was_visible_last_turn() or (self.remainingPlayers == 2 and dest.discovered and dest.delta.oldOwner >= 0)
            if knowDestOwner:
                destOwner = None

                if dest.delta.oldOwner >= 0:
                    destOwner = self.players[dest.delta.oldOwner]
                if sourceOwner == destOwner:
                    # ok we know the players are fighting with each other, we know one move attacked the source tile
                    if sourceOwner.unexplainedTileDelta == 1:
                        logbook.info(f'move {str(source)}->{str(dest)} by p{sourceOwner.index} can be discarded '
                                     f'outright, as it would not have captured a tile and the player '
                                     f'DID capture a tile.')

                        return True

                elif self.remainingPlayers == 2 and destOwner is not None and destOwner.unexplainedTileDelta == 1:
                    logbook.info(f'move {str(source)}->{str(dest)} by p{sourceOwner.index} can be discarded '
                                 f'outright, as it would have captured a tile and instead dest player'
                                 f' p{destOwner.index} gained tiles.')
                    return True

                elif self.remainingPlayers == 2 and sourceOwner.unexplainedTileDelta < 0:
                    if dest.delta.armyMovedHere or dest.delta.unexplainedDelta != 0:
                        logbook.info(f'move {str(source)}->{str(dest)} by p{sourceOwner.index} not discarded despite net tile loss, '
                                     f'because destination appears contested (armyMovedHere={dest.delta.armyMovedHere}, '
                                     f'unexplainedDelta={dest.delta.unexplainedDelta}).')
                    else:
                        logbook.info(f'move {str(source)}->{str(dest)} by p{sourceOwner.index} can be discarded '
                                    f'outright, as it would have captured a tile and instead they lost at '
                                    f'least one net tile. This should be accurate unless the player is being '
                                    f'attacked by more than two players at once.')
                        return True

                elif self.remainingPlayers == 2 and sourceOwner.unexplainedTileDelta == 0 and wouldCapture:
                    logbook.info(f'move {str(source)}->{str(dest)} by p{sourceOwner.index} is sketchy but allowed, '
                                 f'as it would have captured a tile and they did not gain tiles. TODO make this '
                                 f'more of a spectrum and weight these possible moves lower.')

        return False

    def set_fog_moved_from_army_incremented(self, tile: Tile, byPlayer: int, expectedDelta: int | None = None):
        army = 1

        if expectedDelta is not None:
            potentialArmy = tile.delta.oldArmy + expectedDelta
            if potentialArmy <= 0:
                self.set_fog_emergence(tile, 0 - expectedDelta, byPlayer)
                potentialArmy = 1
            army = potentialArmy

        tile.delta.oldArmy = army - expectedDelta

        # this gets done separately, later. WHy would we do it now...?
        # if self.is_army_bonus_turn:
        #     army += 1
        # if (tile.isCity or tile.isGeneral) and self.is_city_bonus_turn:
        #     army += 1

        tile.army = army
        tile.delta.oldOwner = byPlayer
        tile.delta.newOwner = byPlayer

    def set_fog_emergence(self, fromTile: Tile, armyEmerged: int, byPlayer: int):
        logbook.info(f'+++EMERGENCE {repr(fromTile)} = {armyEmerged}')
        self.army_emergences[fromTile] = (armyEmerged, byPlayer)

    def run_movement_into_fog_scan(
            self,
            skipCapturedPlayers,
            possibleMovesDict,
    ):
        """
        Handles moves into fog, or into tiles that BECAME fog, but NOT from tiles where we lost vision of the source and destination as part of the capture.

        @param skipCapturedPlayers:
        @param possibleMovesDict:
        @return:
        """
        logbook.info(f'Tiles with diffs at pre-FOG: {str([str(t) for t in self.unexplained_deltas.keys() if self.unexplained_deltas[t] != 0])}')
        logbook.info(f'Tiles with MovedHere at pre-FOG: {str([str(t) for t in self.moved_here_set])}')
        # now check for destinations into fog
        for x in range(self.cols):
            for y in range(self.rows):
                sourceTile = self.grid[y][x]
                if not sourceTile.delta.armyMovedHere:
                    continue
                if sourceTile.delta.imperfectArmyDelta:
                    continue
                if sourceTile.delta.oldOwner == self.player_index:
                    continue
                if sourceTile.delta.oldOwner in self.teammates:
                    continue
                if sourceTile.delta.oldOwner == -1 or sourceTile.delta.oldOwner in skipCapturedPlayers:
                    continue

                potentialDests = []
                sourceWasAttackedNonLethalOrVacated = sourceTile.delta.armyDelta < 0 and sourceTile.delta.oldOwner == sourceTile.delta.newOwner
                # sourceWasAttackedNonLethalOrVacated = sourceTile.delta.oldArmy + sourceTile.delta.armyDelta < sourceTile.delta.oldArmy
                for potentialDest in sourceTile.movable:
                    if potentialDest.visible:
                        continue

                    if sourceWasAttackedNonLethalOrVacated and self._is_exact_army_movement_delta_dest_match(sourceTile, potentialDest):
                        logbook.info(
                            f'FOG SOURCE SCAN DEST {repr(potentialDest)} SRC {repr(sourceTile)} WAS sourceWasAttackedNonLethalOrVacated {sourceWasAttackedNonLethalOrVacated} FORCE-SELECTED DUE TO EXACT MATCH, BREAKING EARLY')
                        potentialDests = [potentialDest]
                        break
                    # prevents seeing moves into captured-player territory the turn after a capture
                    if potentialDest.delta.oldOwner in skipCapturedPlayers:
                        continue

                    sourceOwnerWouldHaveCapturedNeutral = (
                            self.remainingPlayers == 2
                            and sourceTile.delta.oldOwner >= 0
                            and self.players[sourceTile.delta.oldOwner].unexplainedTileDelta == 0
                            and potentialDest.delta.oldOwner == -1
                            and sourceTile.delta.oldArmy > potentialDest.delta.oldArmy - 1
                    )
                    if potentialDest.delta.imperfectArmyDelta and sourceWasAttackedNonLethalOrVacated and not sourceOwnerWouldHaveCapturedNeutral:
                        logbook.info(
                            f'FOG SOURCE SCAN DEST {repr(potentialDest)} SRC {repr(sourceTile)} WAS potentialDest.delta.imperfectArmyDelta and sourceWasAttackedNonLethalOrVacated, INCLUDING IT AS POTENTIAL DEST')
                        potentialDests.append(potentialDest)
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_shouldnt_track_three_trackers_for_one_stack
                    # covers a stale predicted fog value matching a real unexplained
                    # ARRIVAL on an adjacent visible tile via the lenient partial
                    # match, fabricating a reversed move (8,11->8,12 instead of the
                    # real 8,12->8,11) that ArmyTracker then honored by dragging a
                    # tracker onto the vacated tile. A tile whose army only GREW this
                    # turn cannot be the source of a move OUT, so for sources with a
                    # reliable (non-imperfect) delta require a real army loss before
                    # accepting the lenient match. Imperfect-delta (fog) sources keep
                    # the loose match since their deltas are speculative anyway.
                    elif (not sourceOwnerWouldHaveCapturedNeutral
                            and (sourceTile.delta.imperfectArmyDelta or sourceTile.delta.armyDelta < 0)
                            and self._is_partial_army_movement_delta_match(source=sourceTile, dest=potentialDest)):
                        logbook.info(
                            f'FOG SOURCE SCAN DEST {repr(potentialDest)} SRC {repr(sourceTile)} WAS self._is_partial_army_movement_delta_match(source=sourceTile, dest=potentialDest), INCLUDING IT AS POTENTIAL DEST')
                        potentialDests.append(potentialDest)

                potentialUsKillDests = [d for d in potentialDests if self.is_player_on_team_with(d.delta.oldOwner, self.player_index)]
                if len(potentialUsKillDests) == 1:
                    potentialDests = potentialUsKillDests

                if len(potentialDests) == 1:
                    exclusiveDest = potentialDests[0]
                    # we have our dest...?
                    exactMatch = True
                    if sourceTile.delta.imperfectArmyDelta:
                        exactMatch = False
                    if exclusiveDest.delta.imperfectArmyDelta and not exclusiveDest.delta.lostSight:
                        exactMatch = False
                    if not self._is_exact_army_movement_delta_dest_match(sourceTile, exclusiveDest):
                        exactMatch = False

                    # should have had perfect info of this tile for this case to get hit so should always be this.
                    byPlayer = sourceTile.delta.oldOwner
                    if byPlayer == -1:
                        byPlayer = sourceTile.player
                    if byPlayer == -1:
                        byPlayer = exclusiveDest.player
                    if byPlayer == -1:
                        # we can get here if they attacked a neutral city from fog
                        for adj in sourceTile.movable:
                            if adj.visible and self.is_tile_enemy(adj):
                                byPlayer = adj.player
                                break
                    if byPlayer == -1:
                        # we can get here if they attacked a neutral city from fog
                        for adj in sourceTile.movable:
                            if self.is_tile_enemy(adj):
                                byPlayer = adj.player
                                break

                    logbook.info(
                        f'FOG SOURCE SCAN DEST {repr(exclusiveDest)} SRC {repr(sourceTile)} WAS EXCLUSIVE DEST, EXACT MATCH {exactMatch} INCLUDING IN MOVES, CALCED PLAYER {byPlayer}')

                    self.set_tile_moved(
                        exclusiveDest,
                        sourceTile,
                        fullFromDiffCovered=exactMatch,
                        fullToDiffCovered=exactMatch,
                        byPlayer=byPlayer)
                else:
                    if len(potentialDests) > 0:
                        logbook.info(f'FOG SOURCE SCAN SRC {repr(sourceTile)} RESULTED IN MULTIPLE DESTS {repr([repr(s) for s in potentialDests])}, UNHANDLED FOR NOW')
                    possibleMovesDict[sourceTile] = potentialDests

    def run_island_vision_loss_scan(self, possibleMovesDict):
        # TODO for debugging only
        logbook.info(f'Tiles with diffs at pre-ISLAND-VISION-LOSS: {str([str(t) for t in self.unexplained_deltas.keys() if self.unexplained_deltas[t] != 0])}')
        logbook.info(f'Tiles with MovedHere at pre-ISLAND-VISION-LOSS: {str([str(t) for t in self.moved_here_set])}')
        # now check for island vision loss
        for x in range(self.cols):
            for y in range(self.rows):
                destTile = self.grid[y][x]

                if not destTile.delta.armyMovedHere:
                    continue
                if not destTile.delta.lostSight:
                    continue
                if destTile.delta.oldOwner != self.player_index and destTile.delta.oldOwner not in self.teammates:
                    continue

                potentialSources = []
                destWasAttackedNonLethalOrVacated = destTile.delta.armyDelta < 0  # and destTile.delta.oldOwner == destTile.delta.newOwner
                # destWasAttackedNonLethalOrVacated = True
                # destWasAttackedNonLethalOrVacated = destTile.delta.oldArmy + destTile.delta.armyDelta < destTile.delta.oldArmy

                # prefer most recently moved, followed by smallest capturer
                for potentialSource in sorted(destTile.movable, key=lambda t: (0 - t.lastMovedTurn, t.army)):
                    # we already track our own moves successfully prior to this.
                    if potentialSource.delta.oldOwner == self.player_index or potentialSource.delta.oldOwner in self.teammates or potentialSource.delta.oldOwner == -1:
                        continue
                    if not potentialSource.delta.lostSight:
                        logbook.info(f'ISLAND FOG DEST {repr(destTile)}: SRC {repr(potentialSource)} SKIPPED BECAUSE DIDNT LOSE VISION OF SOURCE, WHICH MEANS IT SHOULD HAVE BEEN CAUGHT BY ANOTHER HANDLER ALREADY (?)')
                        continue
                        # if potentialSource.visible and potentialSource.delta.unexplainedDelta == destTile.delta.unexplainedDelta:
                        #     # IF I DECIDE THIS SHOULD HANDLE VISIBLE UNCOMMENT THIS BLOCK AND FIX evaluate_island_fog_move TO HANDLE VISIBLE SOURCES
                        #     logbook.info(f'ISLAND FOG DEST FROM VISIBLE {repr(destTile)}: SRC {repr(potentialSource)} NOT SKIPPED')
                        #     continue
                        # else:
                        #     logbook.info(f'ISLAND FOG DEST {repr(destTile)}: SRC {repr(potentialSource)} SKIPPED BECAUSE DIDNT LOSE VISION OF SOURCE, WHICH MEANS IT SHOULD HAVE BEEN CAUGHT BY ANOTHER HANDLER ALREADY (?)')
                        #     continue
                    if evaluate_island_fog_move(destTile, potentialSource):
                        byPlayer = potentialSource.delta.oldOwner

                        logbook.info(
                            f'ISLAND FOG DEST {repr(destTile)} SRC {repr(potentialSource)} WAS EXCLUSIVE SOURCE, INCLUDING IN MOVES, CALCED PLAYER {byPlayer}')

                        self.set_tile_moved(
                            destTile,
                            potentialSource,
                            fullFromDiffCovered=True,
                            fullToDiffCovered=True,
                            byPlayer=byPlayer)

                        break

                else:
                    if len(potentialSources) > 0:
                        logbook.info(f'ISLAND FOG DEST {repr(destTile)} RESULTED IN MULTIPLE SOURCES {repr([repr(s) for s in potentialSources])}, UNHANDLED FOR NOW')
                    possibleMovesDict[destTile] = potentialSources

    def run_positive_delta_movement_scan(self, skipCapturedPlayers: typing.List[int], possibleMovesDict: typing.Dict[Tile, typing.List[Tile]], allowFogSource: bool):
        """
        Scan for moves TO a given tile
        """
        fogFlag = ""
        if allowFogSource:
            fogFlag = " (FOG)"

        # TODO for debugging only
        logbook.info(f'Tiles with diffs pre-POS{fogFlag}: {str([str(t) for t in self.unexplained_deltas.keys() if self.unexplained_deltas[t] != 0])}')
        logbook.info(f'Tiles with MovedHere pre-POS{fogFlag}: {str([str(t) for t in self.moved_here_set])}')

        # scan for tiles with positive deltas first, those tiles MUST have been gathered to from a friendly tile by the player they are on, letting us eliminate tons of options outright.
        for x in range(self.cols):
            for y in range(self.rows):
                destTile = self.grid[y][x]
                if not destTile.delta.armyMovedHere or destTile.delta.imperfectArmyDelta:
                    continue  # No imperfect army deltas, and skip if an army moved into us (why?)
                # TODO REMOVE? (? actually this looks like it prevents seeing moves into captured-player territory)
                if destTile.delta.oldOwner in skipCapturedPlayers:
                    continue

                potentialSources = []
                # destWasAttackedNonLethalOrVacatedOrUnmoved = destTile.delta.unexplainedDelta <= 0 and self._teams[destTile.delta.oldOwner] != self._teams[destTile.delta.newOwner]
                wasFriendlyMove = self.team_ids_by_player_index[destTile.delta.oldOwner] == self.team_ids_by_player_index[destTile.delta.newOwner] and destTile.delta.oldOwner != destTile.delta.newOwner
                destWasAttackedNonLethalOrVacatedOrUnmoved = destTile.delta.unexplainedDelta <= 0 and not wasFriendlyMove
                if destWasAttackedNonLethalOrVacatedOrUnmoved:
                    logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} SKIPPED BECAUSE destWasAttackedNonLethalOrVacatedOrUnmoved {destWasAttackedNonLethalOrVacatedOrUnmoved}')
                    continue

                for potentialSource in destTile.movable:
                    if potentialSource.delta.oldOwner == self.player_index:
                        # we already track our own moves successfully prior to this.
                        continue
                    if (
                            not allowFogSource
                            and (
                                    (not potentialSource.visible and not potentialSource.delta.lostSight)
                                    or potentialSource.delta.gainedSight
                            )
                    ):
                        continue
                    # if destWasAttackedNonLethalOrVacatedOrUnmoved and potentialSource.player != destTile.delta.oldOwner:
                    #     logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(potentialSource)} SKIPPED BECAUSE destWasAttackedNonLethalOrVacatedOrUnmoved {destWasAttackedNonLethalOrVacatedOrUnmoved}')
                    #     continue
                    if potentialSource.delta.oldOwner in skipCapturedPlayers:
                        continue
                    isCollisionSignature = (
                        destTile.delta.armyMovedHere
                        and destTile.delta.unexplainedDelta > 0
                        and potentialSource.delta.unexplainedDelta < 0
                        and abs(potentialSource.delta.unexplainedDelta) >= destTile.delta.unexplainedDelta
                    )
                    if (
                        potentialSource.was_visible_last_turn()
                        and self.team_ids_by_player_index[potentialSource.delta.oldOwner] != self.team_ids_by_player_index[destTile.delta.oldOwner]
                        and self.player_index != destTile.player
                        and not isCollisionSignature
                    ):
                        # only the player who owns the resulting tile can move one of their own tiles into it. TODO 2v2...?
                        logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(potentialSource)} SKIPPED BECAUSE potentialSource.was_visible_last_turn() and potentialSource.delta.oldOwner != destTile.player')
                        continue
                    if destTile.delta.armyDelta > 0 and destTile.was_visible_last_turn() and potentialSource.was_visible_last_turn() and potentialSource.delta.armyDelta > 0:
                        msg = f'This shouldnt be possible, two of the same players tiles increasing on the same turn...? {repr(potentialSource)} - {repr(destTile)}'
                        if ENABLE_DEBUG_ASSERTS:
                            raise AssertionError(msg)
                        else:
                            logbook.error(msg)
                        # continue

                    sourceWasAttackedNonLethalOrVacated = potentialSource.delta.armyDelta < 0
                    # if  sourceWasAttackedNonLethalOrVacated and self._is_exact_army_movement_delta_match(potentialSource, destTile):
                    if sourceWasAttackedNonLethalOrVacated and self._is_exact_army_movement_delta_dest_match(potentialSource, destTile):
                        potentialSources = [potentialSource]
                        logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(potentialSource)} FORCE-SELECTED DUE TO EXACT MATCH, BREAKING EARLY')
                        break

                    # no effect on diagonal
                    # if potentialSource.delta.imperfectArmyDelta and (not sourceWasAttackedNonLethalOrVacated or (potentialSource.player >= 0 and potentialSource.player != destTile.delta.oldOwner)):
                    if potentialSource.delta.imperfectArmyDelta and not self._move_would_violate_known_player_deltas(potentialSource, destTile):
                        logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(potentialSource)} INCLUDED AS POTENTIAL SOURCE BUT CONTINUING TO LOOK FOR MORE')
                        potentialSources.append(potentialSource)
                    elif self.remainingPlayers > 2 and self._is_partial_army_movement_delta_match(source=potentialSource, dest=destTile):
                        if destTile.army < 3:
                            logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(potentialSource)} refusing to include potential FFA third party attack because tile appears to have been moved, something seems messed up...')
                        else:
                            logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(potentialSource)} including potential FFA third party attack from fog as tile damager.')
                            potentialSources.append(potentialSource)

                if len(potentialSources) == 1:
                    exclusiveSrc = potentialSources[0]
                    # we have our source...?
                    exactMatch = (
                            not destTile.delta.imperfectArmyDelta
                            and not exclusiveSrc.delta.imperfectArmyDelta
                            and self._is_exact_army_movement_delta_dest_match(exclusiveSrc, destTile)
                    )

                    logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} <- SRC {repr(exclusiveSrc)} WAS EXCLUSIVE SOURCE, EXACT MATCH {exactMatch} INCLUDING IN MOVES')

                    byPlayer = -1
                    if destTile.was_visible_last_turn() and destTile.delta.oldOwner == destTile.player:
                        byPlayer = destTile.player
                    if byPlayer == -1 and exclusiveSrc.was_visible_last_turn():
                        byPlayer = exclusiveSrc.delta.oldOwner
                    if byPlayer == -1 and destTile.was_visible_last_turn() and (destTile.delta.oldOwner == -1 or self.is_player_on_team_with(destTile.player, destTile.delta.oldOwner)) and destTile.delta.oldArmy < destTile.army:
                        byPlayer = destTile.player
                    if byPlayer == -1:
                        byPlayer = exclusiveSrc.delta.oldOwner
                    if byPlayer == -1:
                        byPlayer = destTile.player

                    # Fix for UnitTests/test_fix_set_tile_moved_fog_neutral.py
                    # test_run_positive_delta_movement_scan__unattributable_neutral_fog_source_does_not_crash:
                    # in live 8p FFA games (Human.exe-ffa-2026-09-30_07-15-12---0uXgRCOQ4 t24 and
                    # Human.exe-ffa-2026-09-30_07-46-57---RSGhqHwZ1 t33) an exclusive fog source that we
                    # believe is neutral (delta.oldOwner -1) 'moved' onto a neutral dest tile, so every
                    # fallback above returned -1 and set_tile_moved asserted on 'moves from fog with
                    # unknown ownership'. The fallbacks below mirror the byPlayer attribution chain in
                    # run_attacked_tile_movement_scan, and when no non-neutral owner can be determined
                    # the move is logged and skipped (exactly like the ATTK DELTA SCAN 'UNABLE TO
                    # EXECUTE DUE TO UNABLE TO FIND byPlayer THAT ISNT NEUTRAL' path) instead of
                    # asserting. These only run while byPlayer is -1 so they can only affect cases
                    # that previously crashed.
                    if byPlayer == -1:
                        # the fog source is remembered as neutral; if a visible enemy tile borders it,
                        # the fog tile most likely belongs to that enemy (same as ATTK scan fog-city handling).
                        for adj in exclusiveSrc.movable:
                            if adj.visible and self.is_tile_enemy(adj):
                                byPlayer = adj.player
                                break
                    if byPlayer == -1:
                        for adj in exclusiveSrc.movable:
                            if self.is_tile_enemy(adj):
                                byPlayer = adj.player
                                break
                    if byPlayer == -1 and destTile.delta.oldOwner != -1:
                        # unlike the ATTK scan, the dest here can legitimately be neutral, so only
                        # index players by oldOwner when it is a real player.
                        byPlayer = self.players[destTile.delta.oldOwner].fighting_with_player
                    if byPlayer == -1:
                        possibilities = list(filter(lambda p: (
                            not p.dead
                            and not p.leftGame
                            and p.last_move is None
                            and p.unexplainedTileDelta < 0
                            and p.index != self.player_index
                            and p.index != destTile.delta.oldOwner
                        ), self.players))
                        if len(possibilities) > 0:
                            byPlayer = possibilities[0].index

                    if byPlayer != -1:
                        self.set_tile_moved(
                            destTile,
                            exclusiveSrc,
                            # fullFromDiffCovered=exactMatch, #both this and hardcoding true currently have the same result in tests...?
                            fullFromDiffCovered=True,
                            fullToDiffCovered=True,  # otherwise we try to find the fog move to this tile again. This being wrong should be exceedingly rare, like 3 players all moving to the same tile rare.
                            byPlayer=byPlayer)
                    else:
                        logbook.error(
                            f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} SRC {repr(exclusiveSrc)} UNABLE TO EXECUTE DUE TO UNABLE TO FIND byPlayer THAT ISNT NEUTRAL')
                else:
                    if len(potentialSources) > 0:
                        logbook.info(f'POS DELTA SCAN{fogFlag} DEST {repr(destTile)} RESULTED IN MULTIPLE SOURCES {repr([repr(s) for s in potentialSources])}, UNHANDLED FOR NOW')
                    possibleMovesDict[destTile] = potentialSources

    def run_attacked_tile_movement_scan(self, skipCapturedPlayers: typing.List[int], possibleMovesDict: typing.Dict[Tile, typing.List[Tile]], allowFogSource: bool):
        """
        Note, does not support attacks INTO fog (or attacks that BECAME fog).
        Then attacked dest tiles. This should catch obvious moves from fog as well as all moves between visible tiles.
        currently also catches moves into fog, which it shouldnt...? (TODO IS THIS STILL TRUE?)

        @param skipCapturedPlayers:
        @param possibleMovesDict:
        @param allowFogSource:
        @return:
        """
        fogFlag = ""
        if allowFogSource:
            fogFlag = "(FOG) "

        # TODO for debugging only
        logbook.info(f'Tiles with diffs pre-ATTK{fogFlag}: {str([str(t) for t in self.unexplained_deltas.keys() if self.unexplained_deltas[t] != 0])}')
        logbook.info(f'Tiles with MovedHere pre-ATTK{fogFlag}: {str([str(t) for t in self.moved_here_set])}')

        for x in range(self.cols):
            for y in range(self.rows):
                destTile = self.grid[y][x]
                # if not destTile.delta.armyMovedHere:
                if not destTile.delta.armyMovedHere or destTile.delta.imperfectArmyDelta:
                    continue
                if not allowFogSource and not destTile.visible and not destTile.delta.lostSight:
                    continue
                # TODO REMOVE (? actually this looks like it prevents seeing moves into captured-player territory)
                if destTile.delta.oldOwner in skipCapturedPlayers:
                    continue

                potentialSources = []
                wasFriendlyMove = self.team_ids_by_player_index[destTile.delta.oldOwner] == self.team_ids_by_player_index[destTile.delta.newOwner]
                destWasAttackedNonLethalOrVacated = destTile.delta.armyDelta < 0 and wasFriendlyMove
                # destWasAttackedNonLethalOrVacated = True
                # destWasAttackedNonLethalOrVacated = destTile.delta.oldArmy + destTile.delta.armyDelta < destTile.delta.oldArmy
                for potentialSource in destTile.movable:
                    # we already track our own moves successfully prior to this.
                    if potentialSource.delta.oldOwner == self.player_index:
                        continue
                    if not allowFogSource and not potentialSource.visible and not potentialSource.delta.lostSight:
                        continue
                    if potentialSource.delta.oldOwner in skipCapturedPlayers:
                        continue
                    if potentialSource.was_visible_last_turn() and potentialSource.delta.oldOwner == -1:
                        continue
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_duplicate_army_collision_backwards_into_fog:
                    # a tile's stack can only move once per turn; if its departure was already
                    # attributed (delta.toTile set by an earlier scan pass) it cannot also be the
                    # source of THIS dest's unexplained delta - re-attributing it double-charges
                    # the unexplained (12,9: -161u -> -242u -> -323u across passes).
                    if potentialSource.delta.toTile is not None:
                        continue
                    if potentialSource.delta.armyDelta > 0 and not potentialSource.delta.gainedSight:
                        logbook.info(
                            f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)}: SRC {repr(potentialSource)} SKIPPED BECAUSE GATHERED TO, NOT ATTACKED. potentialSource.delta.armyDelta > 0')
                        # then this was DEFINITELY gathered to, which would make this not a potential source. 2v2 violates this
                        continue
                    wasFriendlyMove = self.team_ids_by_player_index[potentialSource.delta.oldOwner] == self.team_ids_by_player_index[potentialSource.delta.newOwner] and potentialSource.delta.oldOwner != potentialSource.delta.newOwner
                    sourceWasAttackedNonLethalOrVacated = (
                            (potentialSource.delta.unexplainedDelta <= 0 and not wasFriendlyMove)
                            or potentialSource.delta.lostSight
                            or (not potentialSource.visible and allowFogSource)
                    )
                    # sourceWasAttackedNonLethalOrVacated = potentialSource.delta.armyDelta < 0 or potentialSource.delta.lostSight or (not potentialSource.visible and allowFogSource)
                    # if  sourceWasAttackedNonLethalOrVacated and self._is_exact_army_movement_delta_match(potentialSource, destTile):
                    if sourceWasAttackedNonLethalOrVacated and self._is_exact_army_movement_delta_dest_match(potentialSource, destTile):
                        potentialSources = [potentialSource]
                        logbook.info(
                            f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)} SRC {repr(potentialSource)} FORCE-SELECTED DUE TO EXACT MATCH, BREAKING EARLY')
                        break

                    # no effect on diagonal
                    if (
                            potentialSource.delta.imperfectArmyDelta
                            and not destWasAttackedNonLethalOrVacated
                            # no effect on diagonal
                            # and (
                            #     not sourceWasAttackedNonLethalOrVacated
                            #     or (potentialSource.player >= 0 and potentialSource.player != destTile.delta.oldOwner)
                            # )
                            and not self._move_would_violate_known_player_deltas(potentialSource, destTile)
                    ):
                        potentialSources.append(potentialSource)
                    if destWasAttackedNonLethalOrVacated and self.remainingPlayers > 2 and self._is_partial_army_movement_delta_match(
                            source=potentialSource, dest=destTile):
                        if destTile.army < 3:
                            logbook.info(
                                f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)} SRC {repr(potentialSource)} refusing to include potential FFA third party attack because tile appears to have been moved, something seems messed up...')
                        else:
                            logbook.info(
                                f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)} SRC {repr(potentialSource)} including potential FFA third party attack from fog as tile damager.')
                            potentialSources.append(potentialSource)

                if len(potentialSources) == 1:
                    exclusiveSrc = potentialSources[0]
                    # we have our source...?
                    exactDestMatch = (
                            not destTile.delta.imperfectArmyDelta
                            and not exclusiveSrc.delta.imperfectArmyDelta
                            and self._is_exact_army_movement_delta_dest_match(exclusiveSrc, destTile)
                    )
                    exactSourceMatch = (
                            not destTile.delta.imperfectArmyDelta
                            and not exclusiveSrc.delta.imperfectArmyDelta
                            and self._is_exact_army_movement_delta_source_match(exclusiveSrc, destTile)
                    )

                    byPlayer = exclusiveSrc.delta.oldOwner
                    if byPlayer == -1:
                        # we can get here if they attacked a neutral city from fog
                        for adj in exclusiveSrc.movable:
                            if adj.visible and self.is_tile_enemy(adj):
                                byPlayer = adj.player
                                break
                    if byPlayer == -1:
                        # we can get here if they attacked a neutral city from fog
                        for adj in exclusiveSrc.movable:
                            if self.is_tile_enemy(adj):
                                byPlayer = adj.player
                                break
                    if byPlayer == -1 or self.players[byPlayer].last_move is not None:
                        byPlayer = self.players[destTile.delta.oldOwner].fighting_with_player
                    if byPlayer == -1:
                        possibilities = list(filter(lambda p: (
                                not p.dead
                                and not p.leftGame
                                and p.last_move is None
                                and p.unexplainedTileDelta < 0
                                and p.index != self.player_index
                                and p.index != destTile.delta.oldOwner
                        ), self.players))
                        if len(possibilities) > 0:
                            byPlayer = possibilities[0].index

                    logbook.info(
                        f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)} SRC {repr(exclusiveSrc)} WAS EXCLUSIVE SOURCE, EXACT MATCH {exactDestMatch} INCLUDING IN MOVES, CALCED PLAYER {byPlayer}')

                    if byPlayer != -1:
                        self.set_tile_moved(
                            destTile,
                            exclusiveSrc,
                            fullFromDiffCovered=exactSourceMatch,
                            fullToDiffCovered=exactDestMatch,
                            byPlayer=byPlayer)
                    else:
                        logbook.error(
                            f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)} SRC {repr(exclusiveSrc)} UNABLE TO EXECUTE DUE TO UNABLE TO FIND byPlayer THAT ISNT NEUTRAL')
                else:
                    if len(potentialSources) > 0:
                        logbook.info(
                            f'ATTK DELTA SCAN{fogFlag} DEST {repr(destTile)} RESULTED IN MULTIPLE SOURCES {repr([repr(s) for s in potentialSources])}, UNHANDLED FOR NOW')
                    possibleMovesDict[destTile] = potentialSources

    def was_captured_this_turn(self, tile: Tile) -> bool:
        """Returns true if the tile was definitely captured THIS TURN by the player who now owns the tile"""
        if tile.delta.gainedSight:
            return False
        if tile.delta.oldOwner == tile.player:
            return False

        return True

    def handle_game_result(self, won: bool, killer: int = -1):
        self.result = won
        self.complete = True
        if killer >= 0:
            self.players[self.player_index].capturedBy = killer

    def get_tile_index_by_x_y(self, x: int, y: int) -> int:
        return y * self.cols + x

    def get_tile_by_tile_index(self, tileIndex: int) -> Tile:
        return self.tiles_by_index[tileIndex]

    def convert_tile_server_index_to_x_y(self, tileIndex: int) -> typing.Tuple[int, int]:
        y = tileIndex // self.cols
        x = tileIndex % self.cols
        return x, y

    def get_distance_between_or_none(self, tileA: Tile, tileB: Tile) -> int | None:
        return self.distance_mapper.get_distance_between_or_none_dual_cache(tileA, tileB)

    def get_distance_between(self, tileA: Tile, tileB: Tile) -> int:
        return self.distance_mapper.get_distance_between_dual_cache(tileA, tileB)

    def get_distance_matrix_including_obstacles(self, tile: Tile) -> MapMatrixInterface[int]:
        """
        Includes the distance to mountains / undiscovered obstacles (but does not path to the other side of them).

        @param tile:
        @return:
        """

        return self.distance_mapper.get_tile_dist_matrix(tile)

    def is_tile_visible_to(self, tile: Tile, player: int) -> bool:
        team = self.team_ids_by_player_index[player]
        for adj in tile.adjacents:
            if self.is_tile_on_team(adj, team):
                return True

        return False

    @staticmethod
    def _build_teams_array(map: MapBase) -> typing.List[int]:
        if map.teams is not None:
            teams = map.teams.copy()
        else:
            teams = [i for i in range(len(map.players))]

        teams.append(-1)  # put -1 at the end so that if -1 gets passed as the array index, the team is -1 for -1.

        return teams

    @staticmethod
    def get_teams_array(map: MapBase) -> typing.List[int]:
        return map.team_ids_by_player_index

    def get_teammates(self, player: int) -> typing.List[int]:
        """
        INCLUDES the player that was requested in the output.
        DO NOT MODIFY the resulting list.
        """
        return self._teammates_by_player[player]

    def get_teammates_no_self(self, player: int) -> typing.List[int]:
        """
        DOES NOT include the player that was requested in the output. So in an FFA or 1v1, the returned list will always be empty.
        DO NOT MODIFY the resulting list.
        """
        return self._teammates_by_player_no_self[player]

    def clone(self) -> MapBase:
        newMap = deepcopy(self)
        return newMap

    def _update_unexplained_delta(self, tile: Tile, newValue: int):
        tile.delta.unexplainedDelta = newValue
        if newValue == 0:
            self.unexplained_deltas.pop(tile, None)
        else:
            self.unexplained_deltas[tile] = newValue

    def _update_moved_here(self, tile: Tile, isMovedHere: bool):
        if tile.delta.armyMovedHere and not isMovedHere:
            tile.delta.armyMovedHere = False
            self.moved_here_set.discard(tile)
        elif not tile.delta.armyMovedHere and isMovedHere:
            tile.delta.armyMovedHere = True
            self.moved_here_set.add(tile)

    def ensure_lookout_visibles(self, curTile: Tile):
        (x, y) = curTile.coords
        for x2 in range(x - LOOKOUT_RANGE, x + LOOKOUT_RANGE + 1):
            for y2 in range(y - LOOKOUT_RANGE, y + LOOKOUT_RANGE + 1):
                t = self.GetTileModifierSafe(x2, y2)
                if t is not None and t not in curTile.adjacents:
                    curTile.adjacents.append(t)
                    if curTile not in t.visibleTo:
                        t.visibleTo.append(curTile)

    def ensure_observatory_visibles(self, curTile: Tile):
        (x, y) = curTile.coords
        for i in range(1, OBSERVATORY_RANGE + 1):
            left = self.GetTileModifierSafe(x - i, y)
            right = self.GetTileModifierSafe(x + i, y)
            up = self.GetTileModifierSafe(x, y - i)
            down = self.GetTileModifierSafe(x, y + i)
            if left is not None and left not in curTile.adjacents:
                curTile.adjacents.append(left)
                if curTile not in left.visibleTo:
                    left.visibleTo.append(curTile)
            if right is not None and right not in curTile.adjacents:
                curTile.adjacents.append(right)
                if curTile not in right.visibleTo:
                    right.visibleTo.append(curTile)
            if up is not None and up not in curTile.adjacents:
                curTile.adjacents.append(up)
                if curTile not in up.visibleTo:
                    up.visibleTo.append(curTile)
            if down is not None and down not in curTile.adjacents:
                curTile.adjacents.append(down)
                if curTile not in down.visibleTo:
                    down.visibleTo.append(curTile)

    def ensure_normal_visibles(self, curTile: Tile):
        if self.has_misty_veil:
            if curTile not in curTile.adjacents:
                curTile.adjacents.append(curTile)
            if curTile not in curTile.visibleTo:
                curTile.visibleTo.append(curTile)
        else:
            (x, y) = curTile.coords
            for x2 in range(x - 1, x + 2):
                for y2 in range(y - 1, y + 2):
                    t = self.GetTileModifierSafe(x2, y2)
                    if t is not None and t not in curTile.adjacents:
                        curTile.adjacents.append(t)
                        if curTile not in t.visibleTo:
                            t.visibleTo.append(curTile)

    def ensure_watchtower_visibles(self, curTile: Tile):
        hasVision = curTile.isCity or curTile.isGeneral
        if hasVision:
            vis = set()

            q = deque([(0, curTile)])
            while q:
                (curDist, tile) = q.popleft()

                if curDist >= WATCHTOWER_RANGE:
                    continue

                for mv in tile.movable:
                    if mv.tile_index not in vis:
                        vis.add(mv.tile_index)
                        q.append((curDist + 1, mv))

            vis.discard(curTile.tile_index)
            curTile.adjacents = [self.tiles_by_index[i] for i in vis]
            for i in vis:
                t = self.tiles_by_index[i]
                if curTile not in t.visibleTo:
                    t.visibleTo.append(curTile)
        else:
            curTile.adjacents = []
            self.ensure_normal_visibles(curTile)

    def reset_wrong_undiscovered_fog_guess(self, curTile: Tile):
        resetAsCity = False
        if not curTile.discovered:
            if curTile.isCity and (self.is_low_cost_city_game or self.is_walled_city_game):
                resetAsCity = True

        # Tests/test_CityContestation.py::CityContestationTests.test_should_capture_and_contest_city_3_17_when_winning:
        # a fog-guessed player-owned city is PASSABLE (owned land); resetting it to
        # TILE_OBSTACLE flips passability. Cached distance matrices must invalidate or
        # downhill path reconstruction (LoopDetector._walk_downhill) walks a stale field
        # whose only access neighbor silently became impassable and crashes the turn.
        wasObstacle = curTile.isObstacle

        curTile.reset_wrong_undiscovered_fog_guess()

        if curTile.isObstacle != wasObstacle:
            self.distance_mapper.recalculate()
            # UnitTests/test_LoopDetector.py::LoopDetectorUnitTests.test_should_not_throw_when_fog_obstacle_returns:
            # Distances can be rebuilt before the next update_reachable sees the
            # original obstacle layout again. Invalidate that comparison too.
            self._passability_fingerprint = None

        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_reset_wrong_undiscovered_fog_guess_clears_general_refs -
        # live ffa bVK2OP478 t137: when the reset clears a fog-pinned general's
        # isGeneral flag while the tile is still invisible, generals[] and
        # players[].general must drop with it - update_visible_tile's ref cleanup
        # only runs for VISIBLE tiles, so invisible resets left a 100%-confidence
        # "known general" dangling on a tile that was no longer one for 40+ turns.
        for i, t in enumerate(self.generals):
            if i >= len(self.players):
                break
            if t == curTile:
                logbook.info(f' clearing generals[{i}] - reset disproved fog general {curTile}')
                self.generals[i] = None
            player = self.players[i]
            if player.general == curTile:
                logbook.info(f' clearing players[{i}].general - reset disproved fog general {curTile}')
                player.general = None

        if resetAsCity:
            if self.walled_city_base_value is None:
                self.walled_city_base_value = 40
            curTile.isCity = True
            curTile.player = -1
            curTile.army = self.walled_city_base_value

    def set_walled_cities(self, wallCityArmy: int):
        logbook.info(f'UPDATING set_walled_cities WITH {wallCityArmy} army')
        self.is_walled_city_game = True
        oldBaseValue = self.walled_city_base_value
        self.walled_city_base_value = wallCityArmy
        Tile.PATHABLE_CITY_THRESHOLD = wallCityArmy + 1
        Tile.recalc_all_derived(self.tiles_by_index)
        if oldBaseValue is None or wallCityArmy > oldBaseValue:
            self.update_reachable()

        # for tile in self.get_all_tiles():
        #     if not tile.discovered and tile.isCity and tile.army == oldBaseValue:
        #         tile.army = self.walled_city_base_value
        #     if tile.isUndiscoveredObstacle and not tile.isMountain:
        #         tile.isCity = True
        #         tile.army = self.walled_city_base_value
        #         # tile.isTempFogPrediction = True
        #         # tile.visible = False

    def set_teams(self, teams):
        finalTeamIndexes = {}
        finalTeams = None
        if teams is not None:
            self.unique_teams = []
            finalTeams = []
            curTeam = 0
            for player, team in enumerate(teams):
                try:
                    remappedTeam = finalTeamIndexes[team]
                    finalTeams.append(remappedTeam)
                except KeyError:
                    self.unique_teams.append(curTeam)
                    finalTeamIndexes[team] = curTeam
                    finalTeams.append(curTeam)
                    curTeam += 1
                if team == teams[self.player_index] and player != self.player_index:
                    self.teammates.add(player)
            if len(self.unique_teams) == 2 and len(teams) == 4:
                self.is_2v2 = True

        self.teams = finalTeams
        self.team_ids_by_player_index = MapBase._build_teams_array(self)
        for p, t in enumerate(self.team_ids_by_player_index):
            if t != -1:
                self.players[p].team = t
        self._teammates_by_player = [[p.index for p in self.players if p.team == t] for t in self.team_ids_by_player_index]
        self._teammates_by_player[-1].append(-1)  # neutrals only teammate is neutral
        self._teammates_by_player_no_self = [[p.index for p in self.players if p.team == t if p.index != pIdx] for pIdx, t in enumerate(self.team_ids_by_player_index)]
        self._teammates_by_team = [[p.index for p in self.players if p.team == i] for i in range(max(self.team_ids_by_player_index) + 2)]  # +2 so we have an entry for each time ID AND -1
        self._teammates_by_team[-1].append(-1)  # neutrals only teammate is neutral
        self._team_stats = [TeamStats(0, 0, 0, 0, 0, 0, 0, [], [], 0, 0) for i in range(max(self.team_ids_by_player_index) + 2)]  # +2 so we have an entry for each time ID AND -1
        self.friendly_team = self.team_ids_by_player_index[self.player_index]


class Map(MapBase):
    """
    Actual live server map that interacts with the crazy array patch diffs.
    """
    def __init__(self, start_data, data, customMapRaw: typing.Dict[str, object] | None = None):
        # Start Data

        self.stars: typing.List[int] = [0 for x in range(16)]
        self._start_data = start_data
        replay_url = _REPLAY_URLS["na"] + start_data['replay_id']  # String Replay URL # TODO: Use Client Region

        self._map_private = []
        self._cities_private = []
        self._deserts_private = []
        self._player_index_by_color = {
            color: player_index
            for player_index, color in enumerate(start_data.get('playerColors', []))
        }

        # First Game Data, sets up all the private server-array-style-tile-caches
        self._apply_server_patch(data)

        map_grid_y_x: typing.List[typing.List[Tile]] = [[Tile(x, y, tileIndex=self.get_tile_index_by_x_y(x, y)) for x in range(self.cols)] for y in range(self.rows)]
        teams = None
        if 'teams' in start_data:
            teams = start_data['teams']

        mods = []
        spawnFairnessOption: float = 0.5
        opts = {}
        if 'options' in start_data:
            opts = start_data['options']
            if 'modifiers' in opts:
                mods = opts['modifiers']

            # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_threshold_option_semantics_and_relaxation - normalize the transmitted option using the server's zero-as-default behavior.
            rawSpawnFairness = opts.get('spawn_fairness')
            if rawSpawnFairness is not None:
                spawnFairnessOption = normalize_spawn_fairness_option(
                    float(rawSpawnFairness))

            gameSpeed = 1.0
            if 'game_speed' in opts:
                rawSpeed = opts['game_speed']
                if rawSpeed:
                    gameSpeed = float(rawSpeed)

            if gameSpeed > 1.0:
                raise Exception(f"Refusing to play game at game speed {gameSpeed}")

        super().__init__(start_data['playerIndex'], teams, start_data['usernames'], data['turn'], map_grid_y_x, replay_url, start_data['replay_id'], mods)
        self.spawn_fairness_option = spawnFairnessOption

        self._parse_chess_clock(start_data, mods)

        if 'map' in opts and opts['map'] is not None:
            self.is_custom_map = True

        if 'swamps' in start_data:
            self.swamps.update(self.tiles_by_index[i] for i in start_data['swamps'])
            for s in self.swamps:
                s.isSwamp = True

        logbook.info(f'INITIAL SERVER PATCH {json.dumps(data)}')
        self.apply_server_update(data)

        if customMapRaw is not None:
            self.apply_custom_map_known_data(customMapRaw)

    def _parse_chess_clock(self, start_data: dict, mods: typing.List[int]):
        """Set chess_clock_normal / chess_clock_unlimited from the initial game start data.

        The server sends `chessClock.dontLimitMoveSpeed` to distinguish the two modes:
        - True  -> unlimited move speed
        - False/missing -> normal move speed
        If the `chessClock` object is missing but the `chess_clock` modifier id is present,
        we default to normal mode.
        """
        chess_clock_data = start_data.get('chessClock')
        if chess_clock_data is not None:
            if chess_clock_data.get('dontLimitMoveSpeed', False):
                self.chess_clock_unlimited = True
            else:
                self.chess_clock_normal = True
        elif MODIFIER_CHESS_CLOCK in mods:
            self.chess_clock_normal = True

    def __getstate__(self):
        state = super().__getstate__()

        return state

    def __setstate__(self, state):
        super().__setstate__(state)

    def apply_server_update(self, data):
        self._apply_server_patch(data)

        self.update_turn(data['turn'])

        self.update_scores(Score.from_server_scores(self._get_raw_scores_from_data(data)))

        self.lookouts = set()

        self.observatories = set()

        self.swamps = set()

        self.deserts = set()

        # Check each tile for updates indiscriminately
        for idx, tile in enumerate(self.tiles_by_index):
            x, y = tile.coords

            tile_type = self._tile_grid[y][x]
            # if tile_type >= 0:
            #     tile_type = self._player_index_by_color.get(tile_type, tile_type)
            army_count = self._army_grid[y][x]
            isCity = idx in self._visible_cities
            isGeneral = idx in self._visible_generals
            isDesert = idx in self._visible_deserts

            self.update_visible_tile(x, y, tile_type, army_count, isCity, isGeneral, isDesert)

        if self.has_misty_veil and self.has_watchtower:
            # update understanding of visibles
            for tile in self.tiles_by_index:
                if tile.delta.oldOwner not in self._teammates_by_player[self.player_index] and tile.player in self._teammates_by_player[self.player_index]:
                    for mv in tile.movable:
                        if not mv.discovered and mv.isUndiscoveredObstacle:
                            mv.isMountain = True
                            mv.discovered = True
                            mv.isCity = False
                            mv.army = 0

        mapResult = self.update()

        if 'stars' in data:
            self.stars[:] = data['stars']

        for player in self.players:
            player.stars = self.stars[player.index]

        return mapResult

    def _handle_server_game_result(self, result: str, data: typing.Dict[str, int] | None) -> bool:
        killer = -1
        if data is not None and 'killer' in data:
            killer = data['killer']
        won = result == "game_won"

        self.handle_game_result(won=won, killer=killer)

        return self.result

    def _get_raw_scores_from_data(self, data):
        scores = {s['i']: s for s in data['scores']}
        scores = [scores[i] for i in range(len(scores))]

        return scores

    def _apply_server_patch(self, data):
        _apply_diff(self._map_private, data['map_diff'])
        _apply_diff(self._cities_private, data['cities_diff'])
        _apply_diff(self._deserts_private, data['deserts_diff'])

        # Get Number Rows + Columns
        self.rows, self.cols = self._map_private[1], self._map_private[0]

        # Create Updated Tile Grid
        self._tile_grid = [[self._map_private[2 + self.cols * self.rows + y * self.cols + x] for x in range(self.cols)]
                           for y in range(self.rows)]
        # Create Updated Army Grid
        self._army_grid = [[self._map_private[2 + y * self.cols + x] for x in range(self.cols)] for y in
                           range(self.rows)]

        # Update Visible Cities
        self._visible_cities = set(self._cities_private)

        # Update Visible Generals
        self._visible_generals = set(data['generals'])

        self._visible_deserts = set(self._deserts_private)


def new_map_grid(map, initialValueXYFunc):
    return [[initialValueXYFunc(x, y) for y in range(map.rows)] for x in range(map.cols)]


def new_tile_grid(map, initialValueTileFunc: typing.Callable[[Tile], T]) -> typing.List[typing.List[T]]:
    return [[initialValueTileFunc(map.grid[y][x]) for y in range(map.rows)] for x in range(map.cols)]


# cur fastest, 0.0185
# def new_value_grid(map, initValue) -> typing.List[typing.List[int]]:
#     return [[initValue] * map.rows for _ in range(map.cols)]


def new_value_grid(map, initValue: T) -> typing.List[typing.List[T]]:
    return [[initValue] * map.rows for _ in range(map.cols)]


def evaluate_island_fog_move(tile: Tile, candidateTile: Tile) -> bool:
    if tile.visible or candidateTile.visible:
        raise AssertionError(f"wtf, can't call this for visible tiles my guy. tile {repr(tile)} candidateTile {repr(candidateTile)} ")

    if tile.army - candidateTile.army < -1 and candidateTile.player != -1:
        return True
    return False


def _apply_diff(cache, diff):
    i = 0
    a = 0
    while i < len(diff) - 1:
        # offset and length
        a += diff[i]
        n = diff[i + 1]

        cache[a:a + n] = diff[i + 2:i + 2 + n]
        a += n
        i += n + 2

    if i == len(diff) - 1:
        cache[:] = cache[:a + diff[i]]
        i += 1

    assert i == len(diff)
