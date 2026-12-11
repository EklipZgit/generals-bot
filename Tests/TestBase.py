import itertools
import os
import pathlib
import re
import sys
from collections import deque

import logbook
import logbook.handlers
import random
import time
import traceback
import typing
import unittest

from logbook import StreamHandler

import BotHost
import BotLogging
import DebugHelper
from Algorithms import TileIslandBuilder
from ArmyAnalyzer import ArmyAnalyzer
import EarlyExpandUtils
import Gather
import SearchUtils
import base
from ArmyEngine import ArmySimResult
from ArmyTracker import Army, ArmyTracker
from Behavior.ArmyInterceptor import ArmyInterception, ArmyInterceptor, InterceptionOptionInfo
from BehaviorAlgorithms.Flow.FlowGraphModels import FlowExpansionPlanOption
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2
from BehaviorAlgorithms.IterativeExpansion import IslandFlowNode, ArmyFlowExpander, IslandMaxFlowGraph, FlowGraphMethod, FlowExpansionPlanOptionCollection
from BoardAnalyzer import BoardAnalyzer
from DangerAnalyzer import ThreatType, ThreatObj
from Gather import GatherCapturePlan, GatherDebug
from Models import Move
from DistanceMapperImpl import DistanceMapperImpl
from Interfaces import MapMatrixInterface
from MapMatrix import MapMatrix, MapMatrixSet
from Path import Path
from PerformanceTimer import PerformanceTimer
from Sim.GameSimulator import GameSimulator, GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from ViewInfo import ViewInfo, PathColorer, TargetStyle
from Viewer import ViewerProcessHost
from Viewer.ViewerProcessHost import ViewerHost
from base import Colors
from base.client.map import MapBase, Tile, Score, Player, TILE_FOG, TILE_OBSTACLE, MODIFIER_DEFENSELESS
from base.client.tile import Tile, TileDelta, TILE_EMPTY, TILE_MOUNTAIN
from bot_ek0x45 import EklipZBot
from BotModules.BotTimings import BotTimings


__unittest = True
_overrideBypass = os.environ.get('bypass_ui', 'False') == 'True'

class TestBase(unittest.TestCase):
    GLOBAL_BYPASS_REAL_TIME_TEST = False
    GLOBAL_BYPASS_RENDERING = False or _overrideBypass or GLOBAL_BYPASS_REAL_TIME_TEST
    """Change to True to have NO TEST bring up a viewer at all"""

    # __test__ = False
    def __init__(self, methodName: str = ...):
        super().__init__(methodName)
        self._initialized: bool = False
        self._logging_handler = StreamHandler(sys.stderr, logbook.INFO)  #  format_string=LOG_FORMATTER
        self._logging_handler.formatter = BotLogging._CompactFormatter(logbook.handlers.DEFAULT_FORMAT_STRING)
        self._sim_host: GameSimulatorHost = None
        """Set by get_debug_render_bot"""

        self.map: MapBase = None
        self.use_v2_interception: bool = True
        self.bot: EklipZBot = None
        ArmyInterceptor.DEBUG_BYPASS_BAD_INTERCEPTIONS = False

    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        if player == -2:
            player = simHost.sim.sim_map.player_index

        self._sim_host = simHost

        bot = simHost.get_bot(player)
        self.bot = bot
        bot.info_render_gather_values = False
        bot.info_render_centrality_distances = False
        bot.info_render_leaf_move_values = False
        bot.info_render_army_emergence_values = True
        bot.info_render_city_priority_debug_info = False
        bot.info_render_neutral_city_scores = False
        bot.info_render_general_undiscovered_prediction_values = False
        bot.info_render_tile_deltas = False
        bot.info_render_gather_locality_values = False
        bot.info_render_expansion_matrix_values = False
        bot.info_render_intercept_data = False
        bot.info_render_board_analysis_choke_widths = False
        bot.info_render_tile_islands = False

        return bot

    def begin_capturing_logging(self, logLevel: int = logbook.INFO):
        if TestBase.GLOBAL_BYPASS_REAL_TIME_TEST:
            return

        self._logging_handler.level = logLevel
        # without force=True, the first time a logging.log* is called earlier in the code, the config gets set to
        # emptyVal: WARN and basicConfig after that point has no effect without force=True
        # logging.basicConfig(format='%(message)s', level=logLevel, force=True)

        self._logging_handler.push_application()

    def stop_capturing_logging(self):
        # logging.basicConfig(format='%(message)s', level=logbook.CRITICAL, force=True)
        try:
            self._logging_handler.pop_application()
        except:
            pass

    def _initialize(self):
        if not self._initialized:
            self._initialized = True
            # self._set_up_log_stream()
            self.disable_search_time_limits_and_enable_debug_asserts()

    def get_player_index_by_name(self, map: MapBase, player_name_pattern: str) -> int:
        """
        Resolve a replay username to its player index, for generated replay-test move lines.

        Exact matches are preferred. If no exact match exists, `*` matches any run of characters
        and `?` matches exactly one character, which lets tests avoid embedding hard-to-type
        unicode username characters when necessary. Lookups that match zero or multiple players
        fail loudly because queueing replay moves for the wrong player makes the imported repro
        meaningless.

        @param map: Ground-truth test map whose usernames were loaded from the txtmap footer.
        @param player_name_pattern: Exact username, or a username pattern containing */? wildcards.
        @return: The uniquely matching player index.
        """
        exact_matches = [index for index, username in enumerate(map.usernames) if username == player_name_pattern]
        if len(exact_matches) == 1:
            return exact_matches[0]
        if len(exact_matches) > 1:
            raise AssertionError(
                f'player name {player_name_pattern!r} is duplicated at indexes {exact_matches}; '
                f'name-based replay move lookup is ambiguous')

        regex_parts: list[str] = []
        for char in player_name_pattern:
            if char == '*':
                regex_parts.append('.*')
            elif char == '?':
                regex_parts.append('.')
            else:
                regex_parts.append(re.escape(char))
        username_regex = re.compile('^' + ''.join(regex_parts) + '$', re.DOTALL)
        wildcard_matches = [index for index, username in enumerate(map.usernames) if username_regex.match(username)]

        if len(wildcard_matches) == 1:
            return wildcard_matches[0]
        if len(wildcard_matches) > 1:
            matched_names = [map.usernames[index] for index in wildcard_matches]
            raise AssertionError(
                f'player name pattern {player_name_pattern!r} matched multiple players '
                f'{wildcard_matches}: {matched_names!r}')
        raise AssertionError(
            f'player name pattern {player_name_pattern!r} matched no players; '
            f'available usernames: {map.usernames!r}')

    def load_turn_1_map_and_general(self, mapFileName: str) -> typing.Tuple[MapBase, Tile]:
        turn = 1
        board = TextMapLoader.load_map_from_file(f"{mapFileName}")

        map = self.get_test_map(board, turn=turn)
        general = next(t for t in map.pathable_tiles if t.isGeneral)
        general.army = 1
        map.player_index = general.player
        map.friendly_team = map.team_ids_by_player_index[general.player]
        map.generals[general.player] = general
        map.players[general.player].tiles = [general]

        return map, general

    def load_map_and_general_from_string(
            self,
            rawMapDataString: str,
            turn: int | None = None,
            player_index: int = -1,
            respect_undiscovered: bool = False
    ) -> typing.Tuple[MapBase, Tile]:
        board = TextMapLoader.load_map_from_string(rawMapDataString)
        data = TextMapLoader.load_data_from_string(rawMapDataString)
        numPlayers = 0
        for character, index in TextMapLoader.get_player_char_index_map():
            if f'{character}Tiles' in data:
                numPlayers = index + 1

        numPlayers = max(numPlayers, player_index + 1)
        teams = None
        if 'teams' in data:
            teams = data['teams'].split(',')
            teams = [int(t) for t in teams]
            numPlayers = max(numPlayers, len(teams))

        map = self.get_test_map(board, turn=turn, dont_set_seen_visible_discovered=respect_undiscovered, num_players=numPlayers, teams=teams)
        TextMapLoader.load_map_data_into_map(map, data)
        if turn is not None:
            map.turn = turn
        general = next(t for t in map.pathable_tiles if t.isGeneral and (t.player == player_index or player_index == -1))
        map.player_index = general.player
        map.friendly_team = map.team_ids_by_player_index[general.player]
        map.generals[general.player] = general

        map.resume_data = data

        map.distance_mapper = DistanceMapperImpl(map)

        return map, general

    def load_map_and_general(self, mapFilePath: str, turn: int | None = None, player_index: int = -1, respect_undiscovered: bool = False) -> typing.Tuple[MapBase, Tile]:
        try:
            if player_index == -1:
                gameData = TextMapLoader.load_data_from_file(mapFilePath)
                if 'player_index' in gameData:
                    player_index = int(gameData['player_index'])
            rawMapStr = TextMapLoader.get_map_raw_string_from_file(mapFilePath)
            return self.load_map_and_general_from_string(rawMapStr, turn, player_index, respect_undiscovered)
        except:
            logbook.info(f'failed to load file {mapFilePath}')
            raise

    def load_map_and_generals(
            self,
            mapFilePath: str,
            turn: int | None = None,
            player_index: int = -1,
            fill_out_tiles: bool = False,
            respect_player_vision: bool = False
    ) -> typing.Tuple[MapBase, Tile, Tile]:
        rawData = TextMapLoader.get_map_raw_string_from_file(mapFilePath)
        return self.load_map_and_generals_from_string(rawData, turn, player_index, fill_out_tiles, respect_player_vision)

    def load_map_and_generals_2v2(
            self,
            mapFilePath: str,
            turn: int | None = None,
            player_index: int = -1,
            fill_out_tiles: bool = False,
            respect_player_vision: bool = False
    ) -> typing.Tuple[MapBase, Tile, Tile | None, Tile, Tile | None]:
        rawData = TextMapLoader.get_map_raw_string_from_file(mapFilePath)
        return self.load_map_and_generals_2v2_from_string(rawData, turn, player_index, fill_out_tiles, respect_player_vision)

    def load_map_and_generals_2v2_from_string(
            self,
            rawMapStr: str,
            turn: int | None = None,
            player_index: int = -1,
            fill_out_tiles=False,
            respect_player_vision: bool = False
    ) -> typing.Tuple[MapBase, Tile, Tile | None, Tile, Tile | None]:
        map, gen, enemyGen = self.load_map_and_generals_from_string(
            rawMapStr=rawMapStr,
            turn=turn,
            player_index=player_index,
            fill_out_tiles=fill_out_tiles,
            respect_player_vision=respect_player_vision,
        )
        if not map.is_2v2:
            raise AssertionError('something went wrong, not 2v2')
        allyGen = None
        if len(map.teammates) == 0:
            raise AssertionError('something went wrong, no teammates?')
        for teammate in map.teammates:
            allyGen = map.generals[teammate]

        enAllyGen = None
        for player in map.players:
            if player.index == gen.player:
                continue
            if player.index in map.teammates:
                continue
            if player.index == enemyGen.player:
                continue
            enAllyGen = map.generals[player.index]

        return map, gen, allyGen, enemyGen, enAllyGen

    def load_map_and_generals_from_string(
            self,
            rawMapStr: str,
            turn: int | None = None,
            player_index: int = -1,
            fill_out_tiles=False,
            respect_player_vision: bool = False
    ) -> typing.Tuple[MapBase, Tile, Tile]:
        gameData = TextMapLoader.load_data_from_string(rawMapStr)
        if player_index == -1 and 'player_index' in gameData:
            player_index = int(gameData['player_index'])

        rawVisibilityBoard = TextMapLoader.load_map_from_string(rawMapStr)
        map, general = self.load_map_and_general_from_string(rawMapStr, turn, player_index, respect_player_vision)
        # ==============================================================================================
        # fill_out_tiles HARD CONSTRAINTS (covered by Tests/test_TestMapLoading.py - do not regress):
        #
        #   1. A txtmap is written from map.player_index's perspective. Any tile currently VISIBLE to
        #      map.player_index's team (owned by the team, or within the 3x3 vision radius of a
        #      team-owned tile) is GROUND TRUTH. fill_out_tiles may NEVER modify such a tile's army,
        #      owner, or city/general status.
        #   2. Everything else is fog and is fair game for reconciliation:
        #        - a 'D' suffix in the file means discovered-but-not-currently-visible memory.
        #        - a player-owned tile with NO 'D' that is outside vision range is an undiscovered
        #          inferred fog guess (see the format docstring at the top of Sim/TextMapLoader.py).
        #   3. When army must be added to a player's fog tiles, it must be added as FAR from
        #      map.player_index's vision as possible (deepest fog first).
        #
        # protectedFileVisibleTiles = the set of tiles constraint 1 applies to.
        # rawOwnershipByTile = the owner each tile had in the raw file, so reconciliation can detect
        # state the loader itself fabricated (fabricated state is a loader artifact, not file data,
        # and may always be modified / reverted even on tiles inside the protected set).
        # ==============================================================================================
        protectedFileVisibleTiles = set()
        rawOwnershipByTile: typing.Dict[Tile, int] = {}
        if fill_out_tiles:
            friendlyTeamPlayers = {general.player}
            friendlyTeamPlayers.update(map.teammates)
            for row in rawVisibilityBoard:
                for rawTile in row:
                    mapTile = map.At(rawTile.x, rawTile.y)
                    rawOwnershipByTile[mapTile] = rawTile.player
                    # A team tile WITHOUT the 'D' suffix is currently visible and grants 3x3 vision
                    # around it. A team tile WITH 'D' is a stale discovered-but-not-visible memory
                    # (e.g. own land captured by an enemy in the fog - the scoreboard tile count is
                    # authoritative, the map belief is not), so it is NOT protected and grants no vision.
                    if rawTile.player in friendlyTeamPlayers and not rawTile.discovered:
                        protectedFileVisibleTiles.add(mapTile)
                        for adj in mapTile.adjacents:
                            protectedFileVisibleTiles.add(adj)

        enemyGen = None
        botTargetPlayer = None
        if 'bot_target_player' in gameData:
            botTargetPlayer = int(gameData['bot_target_player'])

        chars = TextMapLoader.get_player_char_index_map()

        if botTargetPlayer != -1:
            enemyGen = self._generate_enemy_gen(map, gameData, botTargetPlayer, isTargetPlayer=True)

        for i, player in enumerate(map.players):
            if i != general.player and i != botTargetPlayer and i not in map.teammates:
                enemyChar, _ = chars[i]
                # player.dead = True

                if f'{enemyChar}Score' in gameData:
                    player.score = int(gameData[f'{enemyChar}Score'])
                if f'{enemyChar}Tiles' in gameData:
                    player.tileCount = int(gameData[f'{enemyChar}Tiles'])
                if f'{enemyChar}CityCount' in gameData:
                    player.cityCount = int(gameData[f'{enemyChar}CityCount'])
                if f'{enemyChar}Stars' in gameData:
                    player.stars = float(gameData[f'{enemyChar}Stars'])
                if f'{enemyChar}KnowsKingLocation' in gameData:
                    player.knowsKingLocation = gameData[f'{enemyChar}KnowsKingLocation'].lower() == 'true'
                if f'{enemyChar}KnowsAllyKingLocation' in gameData:
                    player.knowsAllyKingLocation = gameData[f'{enemyChar}KnowsAllyKingLocation'].lower() == 'true'
                if f'{enemyChar}Dead' in gameData:
                    player.dead = gameData[f'{enemyChar}Dead'].lower() == 'true'
                if f'{enemyChar}LeftGame' in gameData:
                    player.leftGame = gameData[f'{enemyChar}LeftGame'].lower() == 'true'
                if f'{enemyChar}LeftGameTurn' in gameData:
                    player.leftGameTurn = int(gameData[f'{enemyChar}LeftGameTurn'])
                if f'{enemyChar}AggressionFactor' in gameData:
                    player.aggression_factor = float(gameData[f'{enemyChar}AggressionFactor'])

                if botTargetPlayer != i and general.player != i and not player.dead:
                    newGen = self._generate_enemy_gen(map, gameData, i, isTargetPlayer=False)
                    if enemyGen is None:
                        enemyGen = newGen

        if fill_out_tiles:
            chars = TextMapLoader.get_player_char_index_map()

            if f'TempFogTiles' in gameData:
                tiles = self.convert_string_to_tile_set(map, gameData[f'TempFogTiles'])
                for tile in tiles:
                    tile.isTempFogPrediction = True
                    # if not tile.isGeneral:
                    #     self.map.reset_wrong_undiscovered_fog_guess(tile)

            if f'LastMovedTiles' in gameData:
                lastMovedData = gameData[f'LastMovedTiles']
                for tileTurnPair in lastMovedData.split(','):
                    if ':' in tileTurnPair:
                        tileIdx, turn = tileTurnPair.split(':')
                        tile = map.At(int(tileIdx) % map.cols, int(tileIdx) // map.cols)
                        tile.lastMovedTurn = int(turn)

            armies = TextMapLoader.load_armies(map, gameData)

            for player in map.players:
                if player.dead:
                    continue
                if player.index == general.player:
                    continue

                enemyScore = None
                enemyTiles = None
                enemyCities = 1

                gen = player.general
                enemyChar, _ = chars[player.index]

                if f'{enemyChar}Score' in gameData:
                    enemyScore = int(gameData[f'{enemyChar}Score'])
                if f'{enemyChar}Tiles' in gameData:
                    enemyTiles = int(gameData[f'{enemyChar}Tiles'])
                if f'{enemyChar}CityCount' in gameData:
                    enemyCities = int(gameData[f'{enemyChar}CityCount'])

                playerChar, _ = chars[general.player]
                playerScore = None
                playerTiles = None
                if f'{playerChar}Score' in gameData:
                    playerScore = int(gameData[f'{playerChar}Score'])
                if f'{playerChar}Tiles' in gameData:
                    playerTiles = int(gameData[f'{playerChar}Tiles'])

                self.ensure_player_tiles_and_scores(map, general, playerTiles, playerScore, gen, enemyTiles, enemyScore, enemyCities, respect_player_vision, armies, protectedFileVisibleTiles)

        # if fill_out_tiles:
        #     for player in map.players:
        #         if player.dead or player.index == general.player or player.index in map.teammates:
        #             continue
        #         enemyChar, _ = chars[player.index]
        #         if f'{enemyChar}Score' not in gameData:
        #             continue
        #         targetScore = int(gameData[f'{enemyChar}Score'])
        #         actualScore = sum(tile.army for tile in map.pathable_tiles if tile.player == player.index)
        #         if actualScore <= targetScore:
        #             continue
        #         finalDropCandidates = SearchUtils.where(
        #             map.pathable_tiles,
        #             lambda t: t not in protectedFileVisibleTiles and t.player == player.index and t.army == 1 and not t.isGeneral and not t.isCity)
        #         finalDropCandidates.sort(key=lambda t: 0 - abs(t.x - general.x) - abs(t.y - general.y))
        #         for tile in finalDropCandidates:
        #             if actualScore <= targetScore:
        #                 break
        #             map.reset_wrong_undiscovered_fog_guess(tile)
        #             actualScore -= 1

        for player in map.players:
            player.score = 0
            player.tileCount = 0
            player.cityCount = 0
            player.cities = []
            player.tiles = []
            player.general = None
        for tile in map.get_all_tiles():
            tile.lastSeen = 0
            if tile.player >= 0:
                tilePlayer = map.players[tile.player]
                tilePlayer.score += tile.army
                tilePlayer.tileCount += 1
                if tile.isGeneral:
                    tilePlayer.cityCount += 1
                    tilePlayer.general = tile
                if tile.isCity:
                    tilePlayer.cityCount += 1
                    tilePlayer.cities.append(tile)
                tilePlayer.tiles.append(tile)

        if fill_out_tiles:
            chars = TextMapLoader.get_player_char_index_map()
            entangledEnemyTilesByPlayer: typing.Dict[int, typing.Set[Tile]] = {}
            if armies is not None:
                for army in armies.values():
                    if army.player not in entangledEnemyTilesByPlayer:
                        entangledEnemyTilesByPlayer[army.player] = set()
                    for ent in army.entangledArmies:
                        entangledEnemyTilesByPlayer[army.player].add(ent.tile)

            def recalc_player_stats():
                for player in map.players:
                    player.score = 0
                    player.tileCount = 0
                    player.cityCount = 0
                    player.cities = []
                    player.tiles = []
                    player.general = None
                for recalcTile in map.get_all_tiles():
                    if recalcTile.player >= 0:
                        recalcPlayer = map.players[recalcTile.player]
                        recalcPlayer.score += recalcTile.army
                        recalcPlayer.tileCount += 1
                        if recalcTile.isGeneral:
                            recalcPlayer.cityCount += 1
                            recalcPlayer.general = recalcTile
                        if recalcTile.isCity:
                            recalcPlayer.cityCount += 1
                            recalcPlayer.cities.append(recalcTile)
                        recalcPlayer.tiles.append(recalcTile)

            # ==========================================================================================
            # GENERIC POST-RECONCILIATION PASS
            # ensure_player_tiles_and_scores has already run for each opponent. This pass forces every
            # player's cityCount / tileCount / score to exactly match the txtmap data, under the HARD
            # CONSTRAINTS documented where protectedFileVisibleTiles is built (top of this function):
            #   1. never modify a visible tile unless the loader itself fabricated its current state
            #      (current owner differs from rawOwnershipByTile - reverting fabrication is allowed),
            #   2. only modify fog tiles, and when ADDING army, add to the deepest fog first,
            #   3. prefer modifying loader-fabricated / entangled-duplicate / temp-fog-prediction tiles
            #      before touching real discovered-fog memory tiles.
            # Order matters: cities first (resetting a fog city changes tileCount and score), then tile
            # counts (changes score), then score last (army-only deltas, no tile count changes).
            # Covered by Tests/test_TestMapLoading.py (all of the test_fill_out_tiles_* repro tests).
            # ==========================================================================================

            distFromVisionByTile: typing.Dict[Tile, int] = {}
            visionSeeds = [t for t in protectedFileVisibleTiles if not t.isObstacle]
            if visionSeeds:
                SearchUtils.breadth_first_foreach_dist(
                    map,
                    visionSeeds,
                    1000,
                    lambda tile, dist: distFromVisionByTile.setdefault(tile, dist) is None,
                    noLog=True)

            def dist_from_vision(t: Tile) -> int:
                # tiles unreachable from vision are the deepest fog of all; treat as maximally far
                return distFromVisionByTile.get(t, 100000)

            def is_loader_fabricated(t: Tile) -> bool:
                # the raw txtmap file did not assign this tile its current owner; the loader fabricated it
                return rawOwnershipByTile.get(t, -1) != t.player

            def may_modify(t: Tile) -> bool:
                # constraint 1: visible file truth is untouchable, loader fabrications are always fixable
                return t not in protectedFileVisibleTiles or is_loader_fabricated(t)

            # Some txtmap files are internally inconsistent: the visible board tiles (untouchable ground
            # truth) themselves contradict the scoreboard data (e.g. scoreboard lags the board by a move
            # at save time - Tests/test_TestMapLoading.py::test_fill_out_tiles_preserves_player_score_from_txtmap,
            # where the friendly visible tiles sum to 440 but bScore=438). When reconciliation is
            # impossible without modifying visible tiles, THE BOARD WINS: record the player+stat here and
            # downgrade the validation failure below to a warning.
            unreconcilable: typing.Set[typing.Tuple[int, str]] = set()

            for player in map.players:
                if player.dead:
                    continue
                playerChar, _ = chars[player.index]
                entangledTiles = entangledEnemyTilesByPlayer.get(player.index, set())

                def modify_preference_key(t: Tile):
                    # constraint 3 ordering, then deepest fog first
                    return (
                        0 if is_loader_fabricated(t) else 1,
                        0 if t in entangledTiles else 1,
                        0 if t.isTempFogPrediction else 1,
                        -dist_from_vision(t),
                    )

                # --- city count reconciliation ---
                if f'{playerChar}CityCount' in gameData:
                    targetCityCount = int(gameData[f'{playerChar}CityCount'])
                    if targetCityCount >= 0:
                        while player.cityCount > targetCityCount:
                            cityCandidates = [
                                t for t in map.get_all_tiles()
                                if t.player == player.index and t.isCity and not t.isGeneral and may_modify(t)]
                            if not cityCandidates:
                                # only visible (file-truth) cities remain; the board wins over the scoreboard
                                unreconcilable.add((player.index, 'CityCount'))
                                break
                            cityCandidates.sort(key=modify_preference_key)
                            map.reset_wrong_undiscovered_fog_guess(cityCandidates[0])
                            recalc_player_stats()
                        while player.cityCount < targetCityCount:
                            # claim a neutral fog city if available, else convert a deep-fog obstacle
                            cityCandidates = [
                                t for t in map.get_all_tiles()
                                if t.player == -1 and t.isCity and not t.isMountain and t not in protectedFileVisibleTiles]
                            if cityCandidates:
                                cityCandidates.sort(key=lambda t: -dist_from_vision(t))
                                cityTile = cityCandidates[0]
                                cityTile.player = player.index
                                cityTile.tile = player.index
                                if cityTile.army == 0:
                                    cityTile.army = 1
                            else:
                                obstacleCandidates = [
                                    t for t in map.get_all_tiles()
                                    if t.isObstacle and not t.isCity and t not in protectedFileVisibleTiles]
                                if not obstacleCandidates:
                                    unreconcilable.add((player.index, 'CityCount'))
                                    break
                                obstacleCandidates.sort(key=lambda t: -dist_from_vision(t))
                                cityTile = obstacleCandidates[0]
                                cityTile.player = player.index
                                cityTile.army = 1
                                cityTile.isCity = True
                                cityTile.isMountain = False
                                cityTile.tile = player.index
                            recalc_player_stats()

                # --- tile count reconciliation ---
                if f'{playerChar}Tiles' in gameData:
                    targetTiles = int(gameData[f'{playerChar}Tiles'])
                    if targetTiles >= 0:
                        while player.tileCount > targetTiles:
                            dropCandidates = [
                                t for t in map.pathable_tiles
                                if t.player == player.index and not t.isGeneral and not t.isCity and may_modify(t)]
                            if not dropCandidates:
                                unreconcilable.add((player.index, 'Tiles'))
                                break
                            dropCandidates.sort(key=modify_preference_key)
                            map.reset_wrong_undiscovered_fog_guess(dropCandidates[0])
                            recalc_player_stats()
                        while player.tileCount < targetTiles:
                            # claim neutral fog land; prefer staying contiguous with the player's
                            # existing territory, then the deepest fog available
                            addCandidates = [
                                t for t in map.pathable_tiles
                                if t.player == -1 and not t.isCity and t not in protectedFileVisibleTiles]
                            if not addCandidates:
                                unreconcilable.add((player.index, 'Tiles'))
                                break
                            addCandidates.sort(key=lambda t: (
                                0 if SearchUtils.any_where(t.adjacents, lambda adj: adj.player == player.index) else 1,
                                -dist_from_vision(t)))
                            tileToAdd = addCandidates[0]
                            tileToAdd.player = player.index
                            tileToAdd.tile = player.index
                            tileToAdd.army = 1
                            recalc_player_stats()

                # --- score reconciliation (army-only, tile counts above are already exact) ---
                if f'{playerChar}Score' in gameData:
                    targetScore = int(gameData[f'{playerChar}Score'])
                    if targetScore >= 0:
                        scoreOverflow = player.score - targetScore
                        if scoreOverflow > 0:
                            trimCandidates = [
                                t for t in map.pathable_tiles
                                if t.player == player.index and t.army > 1 and not t.isGeneral and not t.isCity and may_modify(t)]
                            trimCandidates.sort(key=modify_preference_key)
                            for tile in trimCandidates:
                                if scoreOverflow <= 0:
                                    break
                                reduceBy = min(tile.army - 1, scoreOverflow)
                                tile.army -= reduceBy
                                scoreOverflow -= reduceBy
                            # a fog general may absorb remaining overflow down to 1 army
                            if scoreOverflow > 0 and player.general is not None and player.general.army > 1 and may_modify(player.general):
                                reduceBy = min(player.general.army - 1, scoreOverflow)
                                player.general.army -= reduceBy
                                scoreOverflow -= reduceBy
                            if scoreOverflow > 0:
                                # the surplus lives entirely on visible (untouchable) tiles; board wins
                                unreconcilable.add((player.index, 'Score'))
                            recalc_player_stats()
                        elif scoreOverflow < 0:
                            # constraint 2: pour the missing army into the DEEPEST fog tile available so
                            # tests asserting near-vision fog army values are unaffected
                            addCandidates = [
                                t for t in map.pathable_tiles
                                if t.player == player.index and not t.isCity and may_modify(t)]
                            if addCandidates:
                                addCandidates.sort(key=lambda t: -dist_from_vision(t))
                                addCandidates[0].army += -scoreOverflow
                                recalc_player_stats()
                            else:
                                unreconcilable.add((player.index, 'Score'))

            for player in map.players:
                playerChar, _ = chars[player.index]
                if f'{playerChar}Tiles' in gameData:
                    expectedTiles = int(gameData[f'{playerChar}Tiles'])
                    if (player.index, 'Tiles') in unreconcilable:
                        # visible board truth contradicts the scoreboard; the board wins (see post-pass)
                        logbook.warn(f'load_map_and_generals fill_out_tiles player {player.index} tileCount {player.tileCount} != txtmap {playerChar}Tiles {expectedTiles}, but the mismatch lives on visible (untouchable) tiles; keeping board truth')
                    else:
                        if len(player.tiles) != expectedTiles:
                            raise AssertionError(f'Clone the test that produced this error into test_TestMapLoading.py and add assertions. Error: load_map_and_generals fill_out_tiles player {player.index} len(player.tiles) {len(player.tiles)} != txtmap {playerChar}Tiles {expectedTiles}')
                        if player.tileCount != expectedTiles:
                            raise AssertionError(f'Clone the test that produced this error into test_TestMapLoading.py and add assertions. Error: load_map_and_generals fill_out_tiles player {player.index} player.tileCount {player.tileCount} != txtmap {playerChar}Tiles {expectedTiles}')
                if f'{playerChar}CityCount' in gameData and not player.dead:
                    expectedCityCount = int(gameData[f'{playerChar}CityCount'])
                    expectedCitiesLen = expectedCityCount
                    if player.general is not None:
                        expectedCitiesLen -= 1
                    if (player.index, 'CityCount') in unreconcilable:
                        logbook.warn(f'load_map_and_generals fill_out_tiles player {player.index} cityCount {player.cityCount} != txtmap {playerChar}CityCount {expectedCityCount}, but the mismatch lives on visible (untouchable) tiles; keeping board truth')
                    else:
                        if player.cityCount != expectedCityCount:
                            raise AssertionError(f'Clone the test that produced this error into test_TestMapLoading.py and add assertions. Error: load_map_and_generals fill_out_tiles player {player.index} player.cityCount {player.cityCount} != txtmap {playerChar}CityCount {expectedCityCount}')
                        if len(player.cities) != expectedCitiesLen:
                            raise AssertionError(f'Clone the test that produced this error into test_TestMapLoading.py and add assertions. Error: load_map_and_generals fill_out_tiles player {player.index} len(player.cities) {len(player.cities)} != txtmap {playerChar}CityCount minus general {expectedCitiesLen}')
                if f'{playerChar}Score' in gameData:
                    expectedScore = int(gameData[f'{playerChar}Score'])
                    if (player.index, 'Score') in unreconcilable:
                        logbook.warn(f'load_map_and_generals fill_out_tiles player {player.index} score {player.score} != txtmap {playerChar}Score {expectedScore}, but the mismatch lives on visible (untouchable) tiles; keeping board truth')
                    elif player.score != expectedScore:
                        raise AssertionError(f'Clone the test that produced this error into test_TestMapLoading.py and add assertions. Error: load_map_and_generals fill_out_tiles player {player.index} player.score {player.score} != txtmap {playerChar}Score {expectedScore}')

        map.scores = [Score(p.index, p.score, p.tileCount, p.dead) for p in map.players]

        self.map = map

        return map, general, enemyGen

    def convert_string_to_tile_set(self, map: MapBase, data: str) -> typing.Set[Tile]:
        outputSet = set()
        i = 0
        for v in data:
            if v == "1":
                tile = self.get_tile_by_tile_index(map, i)
                outputSet.add(tile)
            i += 1

        return outputSet

    def convert_string_to_tile_int_dict(self, map: MapBase, data: str) -> typing.Dict[Tile, int]:
        outputSet = {}
        i = 0
        for v in data.split(','):
            if v != "N":
                tile = self.get_tile_by_tile_index(map, i)
                outputSet[tile] = int(v)
            i += 1

        return outputSet

    def get_tile_by_tile_index(self, map: MapBase, tileIndex: int) -> Tile:
        x, y = self.convert_tile_server_index_to_friendly_x_y(map, tileIndex)
        return map.At(x, y)

    def convert_tile_server_index_to_friendly_x_y(self, map: MapBase, tileIndex: int) -> typing.Tuple[int, int]:
        y = tileIndex // map.cols
        x = tileIndex % map.cols
        return x, y

    def set_general_emergence_around(
            self,
            x: int,
            y: int,
            simHost: GameSimulatorHost,
            botPlayer: int,
            emergencePlayer: int,
            emergenceAmt: int = 40,
            doNotSetTargetLocation: bool = False,
            distance: int = 5
    ):
        bot = simHost.get_bot(botPlayer)

        botTile = bot._map.At(x, y)

        def emergenceMarker(t: Tile, dist: int) -> bool:
            bot.armyTracker.emergenceLocationMap[emergencePlayer][t] = (emergenceAmt * 5) // (dist + 5)
            return t.discovered or t.visible

        SearchUtils.breadth_first_foreach_dist(bot._map, [botTile], distance, emergenceMarker)

        bot.armyTracker.emergenceLocationMap[emergencePlayer][bot._map.At(x, y)] += emergenceAmt
        BotTimings.timing_cycle_ended(bot)
        bot.target_player_gather_path = None

    def mark_armies_as_entangled(self, bot: EklipZBot, realLocation: Tile, entangledLocations: typing.List[Tile]):
        army = bot.armyTracker.armies.pop(realLocation, None)
        if army is None:
            army = Army(realLocation)
        army.tile.army = 1

        entangleds = army.get_split_for_fog(entangledLocations)

        for i, tile in enumerate(entangledLocations):
            ent = entangleds[i]
            ent.tile = tile
            ent.expectedPaths = []
            bot.armyTracker.armies[tile] = ent
            tile.army = army.value + 1
            tile.player = army.player
            ent.expectedPaths = ArmyTracker.get_army_expected_path(bot._map, army, bot.general, bot.armyTracker.player_targets)

    def get_test_map(self, tiles: typing.List[typing.List[Tile]], turn: int | None = None, player_index: int = 0, dont_set_seen_visible_discovered: bool = False, num_players: int = -1, teams: typing.List[int] | None = None) -> MapBase:
        self._initialize()
        figureOutPlayerCount = num_players == -1
        num_players = max(num_players, 2)
        for row in tiles:
            for tile in row:
                if not dont_set_seen_visible_discovered:
                    tile.lastSeen = turn
                    tile.visible = True
                    tile.discovered = True
                    # if tile.isMountain:
                    #     tile.tile = TILE_OBSTACLE
                    #     tile.isMountain = False

                if figureOutPlayerCount:
                    num_players = max(num_players, tile.player + 1)

        fakeScores = [Score(n, 1, 1, False) for n in range(0, num_players)]

        usernames = [c for c, idx in TextMapLoader.get_player_char_index_map()]
        if turn is None:
            turn = 1

        map = MapBase(player_index=player_index, teams=teams, user_names=usernames[0:num_players], turn=turn, map_grid_y_x=tiles, replay_url='42069')
        map.update_scores(fakeScores)
        map.update_turn(turn)
        map.update(bypassDeltas=True)
        map.distance_mapper = DistanceMapperImpl(map)
        return map

    def get_from_general_weight_map(self, map: MapBase, general: Tile, negate: bool = False) -> MapMatrixInterface[int]:
        distMap = map.distance_mapper.get_tile_dist_matrix(general)
        if negate:
            distMap = MapMatrix.negate_in_place(distMap)
        return distMap

    def get_opposite_general_distance_map(self, map: MapBase, general: Tile, negate: bool = False) -> MapMatrixInterface[int]:
        furthestTile = self.get_furthest_tile_from_general(map, general)

        furthestMap = map.distance_mapper.get_tile_dist_matrix(furthestTile)
        if negate:
            for tile in map.get_all_tiles():
                furthestMap[tile] = 0 - furthestMap[tile]

        return furthestMap

    def get_test_army_tiles(self, map: MapBase, general: Tile, enemyGen: Tile) -> typing.Tuple[Army, Army]:
        enemyArmy = None
        generalArmy = None
        for tile in map.get_all_tiles():
            if tile.player == enemyGen.player and (enemyArmy is None or enemyArmy.army < tile.army):
                enemyArmy = tile
            elif tile.player == general.player and (generalArmy is None or generalArmy.army < tile.army):
                generalArmy = tile

        # # now include generals
        # for tile in map.get_all_tiles():
        #     if enemyArmy is None and tile.player == enemyGen.player and tile.army > 3:
        #         enemyArmy = tile
        #     elif generalArmy is None and tile.player == general.player and tile.army > 3:
        #         generalArmy = tile

        if enemyArmy is None:
            raise AssertionError("Couldn't find an enemy tile with army > 3")
        if generalArmy is None:
            raise AssertionError("Couldn't find a friendly tile with army > 3")

        return Army(generalArmy), Army(enemyArmy)

    def render_paths(self, map: MapBase, paths: typing.List[Path | None], infoStr: str, viewInfoMod: typing.Callable[[ViewInfo], None] | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return
        viewInfo = self.get_renderable_view_info(map)

        r = 255
        g = 0
        b = 0
        encounteredFirst = False
        for path in paths:
            if path is not None:
                encounteredFirst = True
                viewInfo.paths.appendleft(
                    PathColorer(path, r, g, b, alpha=150, alphaDecreaseRate=5, alphaMinimum=10))
            elif encounteredFirst:
                b += 50
            else:
                continue
            r -= 40
            g += 40
            g = min(255, g)
            r = max(0, r)
            b = min(255, b)

        if viewInfoMod:
            viewInfoMod(viewInfo)

        self.render_view_info(map, viewInfo, infoStr)

    def render_tile_islands(self, map: MapBase, builder: TileIslandBuilder, viewInfoMod: typing.Callable[[ViewInfo], None] | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        viewInfo = self.get_renderable_view_info(map)

        builder.add_tile_islands_to_view_info(viewInfo, printIslandInfoLines=True, renderIslandNames=True)

        if viewInfoMod:
            viewInfoMod(viewInfo)

        self.render_view_info(map, viewInfo)

    def render_moves(self, map: MapBase, infoStr: str, moves1: typing.List[Move | None], moves2: typing.List[Move | None] = None, addlViewInfoLogLines: typing.List[str] | None = None, viewInfoMod: typing.Callable[[ViewInfo], None] | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        viewInfo = self.get_renderable_view_info(map)
        verifiedColors = False
        for move in moves1:
            if move is not None:
                if move.source.player == 1:
                    temp = moves1
                    moves1 = moves2
                    moves2 = temp
                verifiedColors = True
                break
        if not verifiedColors:
            for move in moves2:
                if move is not None:
                    if move.source.player == 0:
                        temp = moves1
                        moves1 = moves2
                        moves2 = temp
                    break

        r = 255
        g = 0
        b = 0
        encounteredFirst = False
        for move in moves1:
            if move is not None:
                encounteredFirst = True
                path = Path()
                path.add_next(move.source)
                path.add_next(move.dest, move.move_half)
                viewInfo.paths.appendleft(
                    PathColorer(path, r, g, b, alpha=150, alphaDecreaseRate=5, alphaMinimum=10))
            elif encounteredFirst:
                b += 40
            else:
                continue
            r -= 20
            g += 20
            g = min(255, g)
            r = max(0, r)
            b = min(255, b)

        r = 0
        g = 0
        b = 255
        if moves2 is not None:
            for move in moves2:
                if move is not None:
                    encounteredFirst = True
                    path = Path()
                    path.add_next(move.source)
                    path.add_next(move.dest, move.move_half)
                    viewInfo.paths.appendleft(
                        PathColorer(path, r, g, b, alpha=150, alphaDecreaseRate=5, alphaMinimum=10))
                elif encounteredFirst:
                    r += 40
                else:
                    continue
                b -= 20
                g += 20
                g = min(255, g)
                b = max(0, b)
                r = min(255, r)

        if addlViewInfoLogLines is not None:
            for line in addlViewInfoLogLines:
                viewInfo.add_info_line(line)

        if viewInfoMod:
            viewInfoMod(viewInfo)

        self.render_view_info(map, viewInfo, infoStr)

    def render_army_analyzer(self, map: MapBase, analyzer: ArmyAnalyzer, alsoRenderPaths: typing.List[Path] | None = None, viewInfoMod: typing.Callable[[ViewInfo], None] | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        viewInfo = ViewInfo(0, map)
        board = BoardAnalyzer(map, analyzer.tileA, None)
        board.rebuild_intergeneral_analysis(analyzer.tileB, possibleSpawns=None)
        board.rescan_chokes()

        # viewInfo.add_targeted_tile(board.intergeneral_analysis.tileC, TargetStyle.YELLOW, radiusReduction=1)

        for tile in map.get_all_tiles():
            tileData = []
            pathWay = analyzer.pathWayLookupMatrix[tile]
            baPw = board.intergeneral_analysis.pathWayLookupMatrix[tile]
            if pathWay is None:
                if baPw is not None:
                    raise AssertionError(f'board pathway for {str(tile)} did not match og analysis pathway. board {str(baPw)} vs {str(pathWay)}')
                viewInfo.topRightGridText[tile] = 'NONE'
                viewInfo.midRightGridText[tile] = 'NONE'
            else:
                if baPw is None:
                    raise AssertionError(f'board pathway for {str(tile)} did not match og analysis pathway. board {str(baPw)} vs {str(pathWay)}')
                # viewInfo.midRightGridText[tile] = f'pd{pathWay.distance}'
                # viewInfo.topRightGridText[tile] = f'pc{len(pathWay.tiles)}'
            # viewInfo.midLeftGridText[tile] = f'ad{analyzer.aMap[tile]}'
            # viewInfo.bottomLeftGridText[tile] = f'bd{analyzer.bMap[tile]}'
            # viewInfo.bottomLeftGridText[tile] = f'c{analyzer.cMap[tile]}'

            if tile in analyzer.chokeWidths:
                viewInfo.bottomMidRightGridText[tile] = f'cw{analyzer.chokeWidths[tile]}'

            if tile in analyzer.interceptChokes:
                viewInfo.bottomMidLeftGridText[tile] = f'ic{analyzer.interceptChokes[tile]}'

            if analyzer.is_choke(tile):
                tileData.append('C')

            if board.outerChokes[tile]:
                tileData.append('O')

            if board.innerChokes[tile]:
                tileData.append('I')

            if tile in analyzer.interceptTurns:
                viewInfo.bottomLeftGridText[tile] = f'it{analyzer.interceptTurns[tile]}'

            if tile in analyzer.interceptDistances:
                viewInfo.midLeftGridText[tile] = f'im{analyzer.interceptDistances[tile]}'

            if tile in analyzer.interceptDistances:
                viewInfo.topRightGridText[tile] = f'a{analyzer.aMap[tile]}'

            if tile in analyzer.interceptDistances:
                viewInfo.midRightGridText[tile] = f'b{analyzer.bMap[tile]}'

            if len(tileData) > 0:
                viewInfo.bottomRightGridText[tile] = ''.join(tileData)

        if alsoRenderPaths:
            for path in alsoRenderPaths:
                viewInfo.color_path(PathColorer(
                    path,
                    175, 0, 255, 255
                ))

        viewInfo.add_info_line('LEGEND:')
        viewInfo.add_info_line('  C: = PathChoke')
        viewInfo.add_info_line('  O: = OuterChoke')
        viewInfo.add_info_line('  I: = InnerChoke')
        viewInfo.add_info_line('  cw: = choke width')
        viewInfo.add_info_line('  ic: = intercept choke distance (the difference between worst case and best case intercept pathing for an army reaching this tile as early as opp could)')
        viewInfo.add_info_line('  it: = intercept turn (which turn in the intercept the tile must be reached by to guarantee a 2-move-intercept-capture assuming the opp moved this way)')
        viewInfo.add_info_line('  im: = intercept moves (worst case moves to achieve the intercept capture, worst case, assuming opp moves along shortest path)')
        viewInfo.add_info_line('  Green circle: = tileA')
        viewInfo.add_info_line('  Red circle: = tileB')

        board.intergeneral_analysis = analyzer
        viewInfo.board_analysis = board
        viewInfo.add_targeted_tile(analyzer.tileA, TargetStyle.GREEN)
        viewInfo.add_targeted_tile(analyzer.tileB, TargetStyle.RED)

        if viewInfoMod:
            viewInfoMod(viewInfo)

        self.render_view_info(map, viewInfo, f'ArmyAnalysis between {analyzer.tileA} and {analyzer.tileB}')

    def render_sim_analysis(self, map: MapBase, simResult: ArmySimResult, viewInfoMod: typing.Callable[[ViewInfo], None] | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        aMoves = [aMove for aMove, bMove in simResult.expected_best_moves]
        bMoves = [bMove for aMove, bMove in simResult.expected_best_moves]

        addlLines = [l.strip() for l in simResult.best_result_state.get_moves_string().split('\n')]

        self.render_moves(map, str(simResult), aMoves, bMoves, addlLines, viewInfoMod=viewInfoMod)

    def disable_search_time_limits_and_enable_debug_asserts(self):
        SearchUtils.BYPASS_TIMEOUTS_FOR_DEBUGGING = DebugHelper.IS_DEBUGGING
        EarlyExpandUtils.DEBUG_ASSERTS = True
        GatherDebug.USE_DEBUG_ASSERTS = True
        BotHost.FORCE_NO_VIEWER = False
        base.client.map.ENABLE_DEBUG_ASSERTS = True

    def enable_search_time_limits_and_disable_debug_asserts(self):
        SearchUtils.BYPASS_TIMEOUTS_FOR_DEBUGGING = False
        EarlyExpandUtils.DEBUG_ASSERTS = False
        GatherDebug.USE_DEBUG_ASSERTS = False
        BotHost.FORCE_NO_VIEWER = False
        base.client.map.ENABLE_DEBUG_ASSERTS = False

    def enable_intercept_bypass_bad_plans(self):
        ArmyInterceptor.DEBUG_BYPASS_BAD_INTERCEPTIONS = True

    def reset_general(self, rawMap, enemyGeneral):
        mapTile = rawMap.At(enemyGeneral.x, enemyGeneral.y)
        rawMap.reset_wrong_undiscovered_fog_guess(mapTile)
        rawMap.generals[enemyGeneral.player] = None

    def reset_map_to_just_generals(self, map: MapBase, turn: int = 16):
        """
        Resets a map to a specific turn, leaving only generals around at whatever army they'd have at that point.
        Resets all cities to 45 army.

        @param map:
        @param turn:
        @return:
        """
        map.turn = turn
        for tile in map.get_all_tiles():
            tile.visible = False
            tile.discovered = False
            tile.isTempFogPrediction = False
            tile.lastSeen = -1
            tile.lastMovedTurn = -1

            if tile.isMountain or tile.isUndiscoveredObstacle:
                tile.tile = TILE_OBSTACLE
                tile.isObstacle = True

            if tile.isCity and tile.isNeutral:
                tile.player = -1
                tile.tile = TILE_OBSTACLE
                continue

            if tile.isCity:
                tile.army = 45
                tile.player = -1
                tile.tile = TILE_OBSTACLE
                continue

            if tile.isGeneral:
                tile.army = turn // 2 + 1
                tile.tile = tile.player
                map.generals[tile.player] = tile
            else:
                tile.army = 0
                tile.player = -1
                tile.tile = TILE_FOG

        for gen in map.generals:
            if not gen or gen.player != map.player_index:
                continue

            for tile in gen.adjacents:
                tile.discovered = True
                tile.tile = TILE_EMPTY if not tile.isMountain else TILE_MOUNTAIN

        Tile.recalc_all_derived(map.tiles_by_index)
        map.update()

    def get_furthest_tile_from_general(self, map: MapBase, general: Tile, manhattan: bool = False) -> Tile:
        maxDist = 0
        furthestTile: Tile | None = None

        if manhattan:
            for tile in map.pathable_tiles:
                dist = map.manhattan_dist(tile, general)
                if dist > maxDist:
                    maxDist = dist
                    furthestTile = tile
            return furthestTile

        distMap = SearchUtils.build_distance_map_matrix_with_skip(map, [general])
        for tile in map.pathable_tiles:
            tileDist = distMap[tile]
            if tileDist > maxDist:
                maxDist = tileDist
                furthestTile = tile

        return furthestTile

    def reset_map_with_enemy_general_discovered_and_gen_as_p0(self, map: MapBase, general: Tile) -> Tile:
        """
        Resets the map and returns the enemy general location (if one existed) or creates one at a far spawn from current general.
        Always makes player general become player 0, and enemy general become player 1

        @param map:
        @param general:
        @return:
        """
        self.reset_map_to_just_generals(map, turn=1)

        enemyGen: Tile | None = None
        if map.generals[0] is None or map.generals[1] is None:
            enemyGen = self.generate_enemy_general_opposite_general(map, general)
        else:
            enemyGen = next(filter(lambda g: g is not None and g != general, map.generals))

        enemyGen.army = general.army

        general.player = 0
        enemyGen.player = 1

        map.generals = [general, enemyGen]
        map.usernames = ['a', 'b']
        map.player_index = 0
        map.friendly_team = map.team_ids_by_player_index[map.player_index]

        map.players = [Player(i) for i in range(2)]
        map.scores = [Score(player.index, total=0, tiles=1, dead=False) for player in map.players]

        map.update()

        return enemyGen


    def generate_opposite_general_and_give_tiles(self, map: MapBase, general: Tile, tileAmount: int = 50, armyOnTiles: int = 1):
        """
        always makes player general become player 0, and enemy general become player 1
        @param map:
        @param general:
        @param tileAmount:
        @param armyOnTiles:
        @return:
        """
        enemyGeneral = self.reset_map_with_enemy_general_discovered_and_gen_as_p0(map, general)

        targetScore = tileAmount * armyOnTiles + general.army

        self.ensure_player_tiles_and_scores(
            map,
            general,
            tileAmount,
            targetScore,
            enemyGeneral,
            tileAmount,
            targetScore)

        return enemyGeneral

    def get_renderable_view_info(self, map: MapBase) -> ViewInfo:
        return ViewerProcessHost.get_renderable_view_info(map)

    def render_view_info(self, map: MapBase, viewInfo: ViewInfo, infoString: str | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        if infoString:
            logbook.info(infoString)
        # titleString = infoString
        # if titleString is None:
        titleString = self._testMethodName.replace('test_', '')
        viewer = ViewerHost(titleString, cell_width=45, cell_height=45, alignTop=True, alignLeft=False, useTestPositions=True, useConfigTestAlignment=True, noLog=True)
        viewer.noLog = True
        if infoString is not None:
            viewInfo.infoText = infoString
        viewer.start()
        viewer.send_update_to_viewer(viewInfo, map, isComplete=False)

        while not viewer.check_viewer_closed():
            viewer.send_update_to_viewer(viewInfo, map, isComplete=False)
            time.sleep(0.1)
        time.sleep(0.2)

    def render_map(self, map: MapBase, infoString: str | None = None, includeTileDiffs: bool = False):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        titleString = infoString
        if titleString is None:
            titleString = self._testMethodName

        viewInfo = ViewerProcessHost.get_renderable_view_info(map)
        if includeTileDiffs:
            EklipZBot.render_tile_deltas_in_view_info(viewInfo, map)
        ViewerProcessHost.render_view_info_debug(titleString, infoString, map, viewInfo)

    def assertTileIn(self, tile: Tile, container: MapMatrix | MapMatrixSet | typing.Container[Tile] | typing.Iterable[Tile]):
        self.assertIn(tile, container)

    def assertTileXYIn(self, map: MapBase, x: int, y: int, container: MapMatrix | MapMatrixSet | typing.Container[Tile] | typing.Iterable[Tile]):
        self.assertIn(map.At(x, y), container)

    def assertCoordsIn(self, map: MapBase, coords: typing.Tuple[int, int], container: MapMatrix | MapMatrixSet | typing.Container[Tile] | typing.Iterable[Tile]):
        x, y = coords
        self.assertIn(map.At(x, y), container)

    def assertOwned(self, player: int, tile: Tile | int, reason: str | None = None):
        if isinstance(tile, int):
            x, y = player, tile
            player = self.map.player_index
            tile = self.map.At(x, y)
        if not reason:
            reason = f'expected player {player} to own {tile}'
        self.assertEqual(player, tile.player, reason)

    def assertOwnedXY(self, x: int, y: int, reason: str | None = None):
        player = self.map.player_index
        self.assertOwnedByXY(player, x, y, reason)

    def assertOwnedByXY(self, player: int, x: int, y: int, reason: str | None = None):
        tile = self.map.At(x, y)
        if not reason:
            reason = f'expected player {player} to own {tile}'
        self.assertEqual(player, tile.player, reason)

    def assertFogOwned(self, player: int, tile: Tile | int, reason: str | None = None):
        if isinstance(tile, int):
            x, y = player, tile
            player = self.bot._map.player_index
            tile = self.bot._map.At(x, y)
        if not reason:
            reason = f'expected player {player} to own {tile} in the fog'
        self.assertEqual(player, tile.player, reason)

    def assertFogOwnedXY(self, x: int, y: int, reason: str | None = None):
        player = self.bot._map.player_index
        self.assertOwnedByXY(player, x, y, reason)

    def assertFogOwnedByXY(self, player: int, x: int, y: int, reason: str | None = None):
        tile = self.bot._map.At(x, y)
        if not reason:
            reason = f'expected player {player} to own {tile} in the fog'
        self.assertEqual(player, tile.player, reason)

    def assertCoordsInPath(self, coords: typing.Tuple[int, int], path: Path, reason: str = ''):
        for tile in path.tileList:
            if coords == tile.coords:
                return

        self.fail(f'Expected {coords} to be in {path} | {reason}'.strip().strip('|').strip())

    def assertNoRepetition(
            self,
            simHost: GameSimulatorHost,
            minForRepetition=1,
            msg="Expected no move repetition.",
            repetitionPlayer: int | None = None):
        moved: typing.List[typing.Dict[Tile, int]] = [{} for player in simHost.bot_hosts]

        for histEntry in simHost.sim.moves_history:
            for i, move in enumerate(histEntry):
                if move is None:
                    continue
                if move.source not in moved[i]:
                    moved[i][move.source] = 0

                moved[i][move.source] = moved[i][move.source] + 1

        failures = []
        for player in range(len(simHost.bot_hosts)):
            if repetitionPlayer is not None and player != repetitionPlayer:
                continue

            playerMoves = moved[player]
            for tile, repetitions in sorted(playerMoves.items(), key=lambda kvp: kvp[1], reverse=True):
                if repetitions > minForRepetition:
                    failures.append(f'player {player} had {repetitions} repetitions of {str(tile)}.')

        if len(failures) > 0:
            self.fail(msg + '\r\n' + '\r\n'.join(failures))

    def assertPlayerTileCount(self, simHost: GameSimulatorHost, player: int, tileCount: int, message: str | None = None):
        simPlayer = simHost.sim.players[player]
        self.assertEqual(tileCount, simPlayer.map.players[player].tileCount, message)

    def assertPlayerTileCountGreater(self, simHost: GameSimulatorHost, player: int, tileCountLessThanPlayers: int, message: str | None = None):
        simPlayer = simHost.sim.players[player]
        self.assertGreater(simPlayer.map.players[player].tileCount, tileCountLessThanPlayers, message)

    def assertPlayerTileCountLess(self, simHost: GameSimulatorHost, player: int, tileCountGreaterThanPlayers: int, message: str | None = None):
        simPlayer = simHost.sim.players[player]
        self.assertLess(simPlayer.map.players[player].tileCount, tileCountGreaterThanPlayers, message)

    def assertPlayerTileVisibleAndCorrect(self, x: int, y: int, sim: GameSimulator, player_index: int):
        playerTile = self.get_player_tile(x, y, sim, player_index)
        mapTile = sim.sim_map.At(x, y)
        self.assertTrue(playerTile.visible, f'tile {x},{y} should have been visible for p{player_index}')
        self.assertTrue(playerTile.discovered, f'tile {x},{y} should have been discovered for p{player_index}')
        self.assertEqual(mapTile.tile, playerTile.tile, f'tile {x},{y} tile mismatched despite perfect vision for p{player_index}')
        self.assertPlayerTileCorrect(x, y, sim, player_index)

    def assertPlayerTileCorrect(self, x: int, y: int, sim: GameSimulator, player_index: int):
        """
        Just asserts that the player has (or has predicted) correct data about the tile, whether visible to the player or not.
        Useful for testing the fog-of-war board state predictions and enemy fog emergence stuff works well, etc.
        @param x:
        @param y:
        @param sim:
        @param player_index:
        @return:
        """
        playerTile = self.get_player_tile(x, y, sim, player_index)
        mapTile = sim.sim_map.At(x, y)
        # Can't assert 'tile' value itself, as the player map may refuse to update the map tile or have fog where sim map has empty, etc.
        #  Often these can and should diverge between player map and sim map with perfect information.
        # self.assertEqual(mapTile.tile, playerTile.tile, f'tile {x},{y} should have been discovered for p{player_index}')
        self.assertEqual(mapTile.army, playerTile.army, f'tile {x},{y} army mismatched for p{player_index}')
        self.assertEqual(mapTile.player, playerTile.player, f'tile {x},{y} player mismatched for p{player_index}')
        self.assertEqual(mapTile.isCity, playerTile.isCity, f'tile {x},{y} isCity mismatched for p{player_index}')
        self.assertEqual(mapTile.isMountain, playerTile.isMountain, f'tile {x},{y} isMountain mismatched for p{player_index}')
        self.assertEqual(mapTile.isGeneral, playerTile.isGeneral, f'tile {x},{y} isGeneral mismatched for p{player_index}')

    def assertNoFriendliesKilled(self, map: MapBase, general: Tile | None = None, allyGen: Tile | None = None):
        """If the ally was alive at sim start (their general is not None) then assert they still own their general and that our general wasnt captured either."""
        if general is None:
            general = map.generals[map.player_index]
            self.assertIsNotNone(general, "bot had no general")

        if allyGen is not None:
            self.assertTrue(allyGen.isGeneral, "ally was killed")
            self.assertTrue(allyGen.player in map.teammates, "ally was killed")
        self.assertEqual(map.player_index, general.player, "bot was killed")

    def assertPlayerTileNotVisible(self, x: int, y: int, sim: GameSimulator, player_index: int) -> Tile:
        playerTile = self.get_player_tile(x, y, sim, player_index)
        self.assertFalse(playerTile.visible)
        return playerTile

    def assertPlayerTileLostVision(self, x: int, y: int, sim: GameSimulator, player_index: int):
        playerTile = self.assertPlayerTileNotVisible(x, y, sim, player_index)
        self.assertTrue(playerTile.discovered, f'tile {x},{y} should have been discovered for p{player_index}')
        mapTile = sim.sim_map.At(x, y)
        # player map should still understand the real owner
        self.assertEqual(mapTile.player, playerTile.player, f'tile {x},{y} player mismatched for p{player_index}')
        self.assertEqual(mapTile.army, playerTile.army, f'tile {x},{y} army mismatched for p{player_index}')
        self.assertEqual(sim.turn - 1, playerTile.lastSeen, f'tile {x},{y} lastSeen wasnt last turn for p{player_index}')
        return playerTile

    def assertGatheredNear(
            self,
            simHost: GameSimulatorHost,
            player: int,
            x: int,
            y: int,
            radius: int,
            requiredAvgTileValue: float = 2
    ):
        sumArmy = SearchUtils.Counter(0)
        countTiles = SearchUtils.Counter(0)
        map = simHost.sim.players[player].map
        sourceTile = map.At(x, y)

        def countFunc(tile: Tile):
            if tile.player == player:
                sumArmy.add(tile.army)
                countTiles.add(1)
        SearchUtils.breadth_first_foreach(map, [sourceTile], radius, countFunc)

        if countTiles.value == 0:
            self.fail(f'there were no tiles for player {player} near {sourceTile} ...?')

        armyPerTile = sumArmy.value / countTiles.value
        if armyPerTile > requiredAvgTileValue:
            self.fail(f'dist {radius} from {str(sourceTile)} had avg {armyPerTile:.1f} army per tile which exceeded {requiredAvgTileValue}. Had {sumArmy.value} army on {countTiles.value} tiles.')

    def assertCleanedUpTilesNear(
            self,
            simHost: GameSimulatorHost,
            player: int,
            x: int,
            y: int,
            radius: int,
            capturedWithinLastTurns: int = 15,
            requireCountCapturedInWindow: int = 10):
        countCaptured = SearchUtils.Counter(0)
        map = simHost.sim.sim_map
        sourceTile = map.At(x, y)

        def countFunc(tile: Tile):
            if tile.player == player and tile.turn_captured > map.turn - capturedWithinLastTurns:
                countCaptured.add(1)
        SearchUtils.breadth_first_foreach(map, [sourceTile], radius, countFunc)

        if countCaptured.value < requireCountCapturedInWindow:
            self.fail(f'dist {radius} from {str(sourceTile)} only had {countCaptured.value} captured tiles, required {requireCountCapturedInWindow}.')

    def assertMinArmyNear(self, playerMap: MapBase, tile: Tile, player: int, minArmyAmount: int, distance: int = 3, reason: str = ''):
        self.assertMinArmyNearTiles(playerMap, [tile], player, minArmyAmount, distance, reason)

    def assertMinArmyNearXY(self, x: int, y: int, minArmyAmount: int, distance: int = 3, reason: str = ''):
        self.assertMinArmyNearTiles(self.map, [self.map.At(x, y)], self.map.player_index, minArmyAmount, distance, reason)


    def assertMinArmyNearTiles(self, playerMap: MapBase, tiles: typing.Iterable[Tile], player: int, minArmyAmount: int, distance: int = 3, reason: str = ''):
        counter = SearchUtils.Counter(0)
        def armyCounter(t: Tile):
            if t.player == player:
                counter.add(t.army - 1)

        SearchUtils.breadth_first_foreach(playerMap, tiles, maxDepth=distance, foreachFunc=armyCounter)

        if len(reason) > 0:
            reason = f': {reason}'

        self.assertGreater(counter.value, minArmyAmount - 1, f'Expected {"|".join(str(tile) for tile in tiles)} to have at least {minArmyAmount} army within {distance} tiles of it for player {player}, instead found {counter.value}{reason}')
        logbook.info(f'{"|".join(str(tile) for tile in tiles)} had {counter.value} army within {distance} (min was {minArmyAmount}) for player {player}')

    def assertTileNearOtherTile(self, playerMap: MapBase, expectedLocation: Tile, actualLocation: Tile, distance: int = 3):
        found = SearchUtils.breadth_first_find_queue(playerMap, [expectedLocation], lambda t, a, d: t == actualLocation, maxDepth=1000, noNeutralCities=True)
        if not found:
            self.fail(f'Expected {str(expectedLocation)} to be within {distance} of {str(actualLocation)}, but no path was found at all.')

        self.assertLess(found.length, distance + 1, f'Expected {str(expectedLocation)} to be within {distance} of {str(actualLocation)}, but found {found.length}')

    def assertEmergenceLessThanXY(self, bot: EklipZBot, x: int, y: int, thanValue: float, emergencePlayer: int = -1):
        if emergencePlayer == -1:
            emergencePlayer = bot.targetPlayer
        if emergencePlayer == -1:
            self.fail(f'bot target player was {bot.targetPlayer}; you\'ll need to explicitly specify the emergencePlayer for this call.')

        tile = bot._map.At(x, y)
        emg = bot.armyTracker.get_tile_emergence_for_player(tile, emergencePlayer)
        self.assertLess(emg, thanValue, f'expected {emergencePlayer} emergence on {tile} to be less than {thanValue}; found {emg}')

    def assertEmergenceGreaterThanXY(self, bot: EklipZBot, x: int, y: int, thanValue: float, emergencePlayer: int = -1):
        if emergencePlayer == -1:
            emergencePlayer = bot.targetPlayer
        if emergencePlayer == -1:
            self.fail(f'bot target player was {bot.targetPlayer}; you\'ll need to explicitly specify the emergencePlayer for this call.')

        tile = bot._map.At(x, y)
        emg = bot.armyTracker.get_tile_emergence_for_player(tile, emergencePlayer)
        self.assertGreater(emg, thanValue, f'expected {emergencePlayer} emergence on {tile} to be greater than {thanValue}; found {emg}')

    def assertEmergenceLessThan(self, bot: EklipZBot, tile: Tile, thanValue: float, emergencePlayer: int = -1):
        self.assertEmergenceLessThanXY(bot, tile.x, tile.y, thanValue, emergencePlayer)

    def assertEmergenceGreaterThan(self, bot: EklipZBot, tile: Tile, thanValue: float, emergencePlayer: int = -1):
        self.assertEmergenceGreaterThanXY(bot, tile.x, tile.y, thanValue, emergencePlayer)

    def assertValidGeneralPosition(self, bot: EklipZBot, tile: Tile, enemyPlayer: int = -1):
        if enemyPlayer == -1:
            enemyPlayer = bot.targetPlayer
        if enemyPlayer == -1:
            self.fail(f'bot target player was {bot.targetPlayer}; you\'ll need to explicitly specify the enemyPlayer for this call.')

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyPlayer][tile], f'expected {tile} to be a valid general location for player {enemyPlayer}, however it was invalid.')

    def assertInvalidGeneralPosition(self, bot: EklipZBot, tile: Tile, enemyPlayer: int = -1):
        if enemyPlayer == -1:
            enemyPlayer = bot.targetPlayer
        if enemyPlayer == -1 and tile.isGeneral and tile.player != -1 and tile.player != bot.general.player:
            enemyPlayer = tile.player
        if enemyPlayer == -1:
            self.fail(f'bot target player was {bot.targetPlayer}; you\'ll need to explicitly specify the enemyPlayer for this call.')

        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyPlayer][tile], f'expected {tile} to be an invalid general location for player {enemyPlayer}, however it was valid.')

    def assertValidGeneralPositionXY(self, bot: EklipZBot, x: int, y: int, enemyPlayer: int = -1):
        self.assertValidGeneralPosition(bot, bot._map.At(x, y), enemyPlayer)

    def assertInvalidGeneralPositionXY(self, bot: EklipZBot, x: int, y: int, enemyPlayer: int = -1):
        self.assertInvalidGeneralPosition(bot, bot._map.At(x, y), enemyPlayer)

    def assertMovesValid(self, moveList: typing.List[Move]):
        failures = []
        for move in moveList:
            if move.dest not in move.source.movable:
                failures.append(move)

        if failures:
            self.fail(f'Invalid moves found: {" | ".join([str(m) for m in failures])}')

    def get_emergence_xy(self, bot, x, y, emergencePlayer: int = -1) -> float:
        if emergencePlayer == -1:
            emergencePlayer = bot.targetPlayer
        if emergencePlayer == -1:
            self.fail(f'bot target player was {bot.targetPlayer}; you\'ll need to explicitly specify the emergencePlayer for this call.')

        tile = bot._map.At(x, y)
        return bot.armyTracker.get_tile_emergence_for_player(tile, emergencePlayer)

    def get_player_tile(self, x: int, y: int, sim: GameSimulator, player_index: int) -> Tile:
        player = sim.players[player_index]
        tile = player.map.At(x, y)
        return tile

    def get_player_largest_tile(self, sim: GameSimulator, player_index: int) -> Tile:
        largest = None
        for tile in sim.sim_map.get_all_tiles():
            if tile.player == player_index and (largest is None or largest.army < tile.army):
                largest = tile
        return largest

    def render_sim_map_from_all_perspectives(self, sim):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        simMapViewInfo = ViewInfo(3, sim.sim_map)
        self.render_view_info(sim.sim_map, simMapViewInfo, 'Sim Map Raw')
        for player in sim.players:
            playerViewInfo = ViewInfo(3, player.map)
            self.render_view_info(player.map, playerViewInfo, f'p{player.index} view')

    def ensure_player_tiles_and_scores(
            self,
            map: MapBase,
            general: Tile,
            generalTileCount: int,
            generalTargetScore: int | None = None,
            enemyGeneral: Tile = None,
            enemyGeneralTileCount: int = None,
            enemyGeneralTargetScore: int = None,
            enemyCityCount: int = 1,
            respectPlayerVision: bool = False,
            armies: typing.Dict[Tile, Army] | None = None,
            protectedFileVisibleTiles: typing.Set[Tile] | None = None
    ):
        """
        Leave enemy params empty to match the general values evenly (and create an enemy general opposite general)
        -1 means leave the map alone, keep whatever tiles and army amounts are already on the map
        """

        if protectedFileVisibleTiles is None:
            protectedFileVisibleTiles = set()

        bannedEnemyTiles: typing.Set[Tile] = set()
        skipArmyTiles = set()
        entangledEnemyTilesByPlayer: typing.Dict[int, typing.List[Tile]] = {}
        if armies:
            for army in armies.values():
                if army.tile in skipArmyTiles:
                    continue
                if army.player not in entangledEnemyTilesByPlayer:
                    entangledEnemyTilesByPlayer[army.player] = []
                for entangled in army.entangledArmies:
                    skipArmyTiles.add(entangled.tile)
                    entangledEnemyTilesByPlayer[army.player].append(entangled.tile)
        if respectPlayerVision:
            for tile in map.get_all_tiles():
                if tile.player == general.player:
                    for adj in tile.adjacents:
                        if adj.isObstacle:
                            continue
                        if adj.player == -1:
                            bannedEnemyTiles.add(adj)

        if enemyGeneral is None:
            enemyGeneral = map.generals[(general.player + 1) % 2]
        if enemyGeneral is None:
            enemyGeneral = self.generate_enemy_general_opposite_general(map, general)

        if enemyGeneralTargetScore is None:
            enemyGeneralTargetScore = generalTargetScore

        if enemyGeneralTileCount is None:
            enemyGeneralTileCount = generalTileCount

        enemyMap = self.get_from_general_weight_map(map, enemyGeneral)
        countCitiesEnemy = SearchUtils.Counter(SearchUtils.count(map.pathable_tiles, lambda tile: tile.player == enemyGeneral.player and (tile.isGeneral or tile.isCity)))

        if not respectPlayerVision:
            iter = 0
            while countCitiesEnemy.value > enemyCityCount:
                for tile in map.get_all_tiles():
                    if tile.player == enemyGeneral.player and tile.isCity and not SearchUtils.any_where(tile.adjacents, lambda adj: map.is_tile_friendly(adj)):
                        countCitiesEnemy.add(-1)
                        tile.reset_wrong_undiscovered_fog_guess()
                        break
                iter += 1
                if iter > 30:
                    raise AssertionError('infinite looped trying to reduce enemy real fog cities')

        countTilesEnemy = SearchUtils.Counter(SearchUtils.count(map.pathable_tiles, lambda tile: tile.player == enemyGeneral.player))
        countScoreEnemy = SearchUtils.Counter(enemyGeneral.army)

        newTiles = set()

        genDistMap = self.get_from_general_weight_map(map, general)
        playerLandDistByTile: typing.Dict[Tile, int] = {}
        playerLandTiles = SearchUtils.where(map.pathable_tiles, lambda tile: tile.player == general.player)
        SearchUtils.breadth_first_foreach_dist(
            map,
            playerLandTiles,
            100,
            lambda tile, dist: playerLandDistByTile.setdefault(tile, dist) is None,
            noLog=True)

        def get_player_land_dist(tile: Tile) -> int:
            return playerLandDistByTile.get(tile, 100000)

        countTilesGeneral = SearchUtils.Counter(
            SearchUtils.count(map.pathable_tiles, lambda tile: tile.player == general.player))
        countScoreGeneral = SearchUtils.Counter(general.army)

        if enemyGeneralTileCount == -1:
            enemyGeneralTileCount = countTilesEnemy.value
        if enemyGeneralTargetScore == -1:
            enemyGeneralTargetScore = map.players[enemyGeneral.player].score

        if generalTileCount == -1:
            generalTileCount = countTilesGeneral.value
        if generalTargetScore == -1:
            generalTargetScore = map.players[general.player].score

        def generateTilesFunc(tile: Tile, dist: int):
            if tile.isGeneral:
                return tile.isObstacle

            tileToGen = genDistMap[tile]
            tileToOp = enemyMap[tile]

            if tile.isObstacle and tile not in bannedEnemyTiles:
                countPlayerAdj = SearchUtils.count(tile.adjacents, lambda t: t.player == general.player)
                if countPlayerAdj == 0 and countCitiesEnemy.value < enemyCityCount and tileToOp < tileToGen:
                    tile.player = enemyGeneral.player
                    tile.army = 1
                    tile.isCity = True
                    tile.isMountain = False
                    tile.tile = enemyGeneral.player
                    countTilesEnemy.add(1)
                    countCitiesEnemy.add(1)
                    newTiles.add(tile)
                return tile.isObstacle

            if tile.isNeutral and not tile.isCity:
                if tileToGen < tileToOp:
                    if countTilesGeneral.value < generalTileCount:
                        tile.player = general.player
                        tile.army = 1
                        countTilesGeneral.add(1)
                        newTiles.add(tile)
                elif enemyGeneralTileCount:
                    canAddEnemyTileWithoutScoreOverflow = enemyGeneralTargetScore is None or enemyGeneralTargetScore < 0 or countScoreEnemy.value < enemyGeneralTargetScore
                    if countTilesEnemy.value < enemyGeneralTileCount and tile not in bannedEnemyTiles and canAddEnemyTileWithoutScoreOverflow:
                        tile.player = enemyGeneral.player
                        tile.army = 1
                        countTilesEnemy.add(1)
                        newTiles.add(tile)
            if tile.player == general.player:
                countScoreGeneral.add(tile.army)
            if tile.player == enemyGeneral.player and tile not in skipArmyTiles:
                countScoreEnemy.add(tile.army)

            return tile.isObstacle

        SearchUtils.breadth_first_foreach_dist(
            map,
            [general, enemyGeneral],
            100,
            generateTilesFunc,
            bypassDefaultSkip=True)

        def reset_enemy_generated_fog_tile(tile: Tile) -> bool:
            if tile.player != enemyGeneral.player:
                return False
            if tile.isGeneral:
                return False
            oldArmy = tile.army
            wasCity = tile.isCity
            map.reset_wrong_undiscovered_fog_guess(tile)
            countTilesEnemy.add(-1)
            countScoreEnemy.add(-oldArmy)
            if wasCity:
                countCitiesEnemy.add(-1)
            newTiles.discard(tile)
            return True

        if enemyGeneralTileCount is not None and enemyGeneralTileCount >= 0 and countTilesEnemy.value > enemyGeneralTileCount and not respectPlayerVision:
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army:
            # Txtmap resume data owns the target player's tile count. Trim excess generated fog land before army-score balancing so the score reconciliation does not preserve armies on tiles that should not exist.
            generatedFogCandidates = SearchUtils.where(
                map.get_all_tiles(),
                lambda t: t.player == enemyGeneral.player and not t.isGeneral and not t.isCity and (t in newTiles or t.isTempFogPrediction or not t.discovered))
            generatedFogCandidates.sort(key=lambda t: 0 - map.distance_mapper.get_distance_between(general, t))
            for tile in generatedFogCandidates:
                if countTilesEnemy.value <= enemyGeneralTileCount:
                    break
                reset_enemy_generated_fog_tile(tile)

        if armies is not None and not respectPlayerVision:
            # Collapse duplicate entangled fog army predictions: keep one army location with value,
            # and reduce duplicate entangled positions to minimum army so they do not over-inflate score.
            for tile in entangledEnemyTilesByPlayer.get(enemyGeneral.player, []):
                if tile in protectedFileVisibleTiles or tile.player != enemyGeneral.player or tile.isGeneral:
                    continue
                if tile.army > 1:
                    oldArmy = tile.army
                    tile.army = 1
                    if tile not in skipArmyTiles:
                        countScoreEnemy.add(1 - oldArmy)

        def can_reset_enemy_fog_tile(tile: Tile) -> bool:
            if tile in protectedFileVisibleTiles:
                return False
            if tile.player != enemyGeneral.player:
                return False
            if tile.isGeneral:
                return False
            if tile in bannedEnemyTiles:
                return False
            if tile.discovered and not tile.isTempFogPrediction:
                return False
            return True

        def reset_enemy_fog_tile(tile: Tile) -> bool:
            if not can_reset_enemy_fog_tile(tile):
                return False
            oldArmy = tile.army
            map.reset_wrong_undiscovered_fog_guess(tile)
            countTilesEnemy.add(-1)
            if tile not in skipArmyTiles:
                countScoreEnemy.add(-oldArmy)
            return True

        if enemyGeneralTileCount is not None and enemyGeneralTileCount >= 0 and countTilesEnemy.value > enemyGeneralTileCount and not respectPlayerVision:
            # Prefer dropping ambiguous entangled predictions first.
            for tile in entangledEnemyTilesByPlayer.get(enemyGeneral.player, []):
                if countTilesEnemy.value <= enemyGeneralTileCount:
                    break
                reset_enemy_fog_tile(tile)

            # Then drop outskirt / temp fog guesses until target tile count is met.
            if countTilesEnemy.value > enemyGeneralTileCount:
                outskirtCandidates = SearchUtils.where(
                    map.get_all_tiles(),
                    lambda t: can_reset_enemy_fog_tile(t))
                outskirtCandidates.sort(key=lambda t: (0 if t.isTempFogPrediction else 1, -enemyMap[t], -t.army))
                for tile in outskirtCandidates:
                    if countTilesEnemy.value <= enemyGeneralTileCount:
                        break
                    reset_enemy_fog_tile(tile)

        # Handle general player tile count overflow - only drop fog tiles, never visible tiles.
        # protectedFileVisibleTiles contains the tiles VISIBLE to the friendly team in the txtmap
        # (file ground truth, untouchable); anything NOT in it is fog and may be dropped.
        # Tests/test_TestMapLoading.py::TestMapLoadingTests.test_fill_out_tiles_preserves_enemy_tile_count
        if generalTileCount is not None and generalTileCount >= 0 and countTilesGeneral.value > generalTileCount and not respectPlayerVision:
            generalFogCandidates = SearchUtils.where(
                map.get_all_tiles(),
                lambda t: t not in protectedFileVisibleTiles and t.player == general.player and not t.isGeneral and not t.isCity)
            generalFogCandidates.sort(key=lambda t: (0 if t.isTempFogPrediction else 1, -genDistMap[t], -t.army))
            for tile in generalFogCandidates:
                if countTilesGeneral.value <= generalTileCount:
                    break
                oldArmy = tile.army
                map.reset_wrong_undiscovered_fog_guess(tile)
                countTilesGeneral.add(-1)
                countScoreGeneral.add(-oldArmy)

        if enemyGeneralTargetScore is not None and enemyGeneralTargetScore >= 0 and not respectPlayerVision:
            actualEnemyTiles = SearchUtils.where(map.pathable_tiles, lambda t: t.player == enemyGeneral.player)
            actualEnemyScore = sum(t.army for t in actualEnemyTiles)
            scoreOverflow = actualEnemyScore - enemyGeneralTargetScore
            if scoreOverflow > 0:
                entangledSet = set(entangledEnemyTilesByPlayer.get(enemyGeneral.player, []))
                scoreTrimCandidates = SearchUtils.where(
                    actualEnemyTiles,
                    lambda t: t not in protectedFileVisibleTiles and t.army > 1 and not t.isGeneral and not t.isCity and (t in entangledSet or can_reset_enemy_fog_tile(t)))
                scoreTrimCandidates.sort(key=lambda t: (0 if t in entangledSet else 1, 0 if t.isTempFogPrediction else 1, -enemyMap[t], -t.army))
                for tile in scoreTrimCandidates:
                    if scoreOverflow <= 0:
                        break
                    reducible = tile.army - 1
                    if reducible <= 0:
                        continue
                    reduceBy = min(reducible, scoreOverflow)
                    tile.army -= reduceBy
                    scoreOverflow -= reduceBy

                if scoreOverflow > 0:
                    fallbackTrimCandidates = SearchUtils.where(
                        actualEnemyTiles,
                        lambda t: t not in protectedFileVisibleTiles and t.army > 1 and not t.isGeneral and not t.isCity)
                    fallbackTrimCandidates.sort(key=lambda t: (0 if t in entangledSet else 1, -t.army))
                    for tile in fallbackTrimCandidates:
                        if scoreOverflow <= 0:
                            break
                        reducible = tile.army - 1
                        if reducible <= 0:
                            continue
                        reduceBy = min(reducible, scoreOverflow)
                        tile.army -= reduceBy
                        scoreOverflow -= reduceBy

                if scoreOverflow > 0 and enemyGeneral not in protectedFileVisibleTiles and enemyGeneral.army > 1:
                    reduceBy = min(enemyGeneral.army - 1, scoreOverflow)
                    enemyGeneral.army -= reduceBy
                    scoreOverflow -= reduceBy

                if scoreOverflow > 0 and len(protectedFileVisibleTiles) == 0:
                    raise AssertionError(f"Enemy General {enemyGeneral.player} still has score overflow {scoreOverflow} while reconciling fog armies to target score {enemyGeneralTargetScore}")

            countScoreEnemy.value = sum(t.army for t in map.pathable_tiles if t.player == enemyGeneral.player)

        if enemyGeneralTargetScore is not None and countScoreEnemy.value > enemyGeneralTargetScore and enemyGeneral not in protectedFileVisibleTiles:
            countScoreEnemy.value = countScoreEnemy.value - enemyGeneral.army + 1
            enemyGeneral.army = 1

        if enemyGeneralTargetScore is not None and countScoreEnemy.value > enemyGeneralTargetScore and len(protectedFileVisibleTiles) == 0:
            raise AssertionError(f"Enemy General {enemyGeneral.player} countScoreEnemy.value {countScoreEnemy.value} > enemyGeneralTargetScore {enemyGeneralTargetScore}. Have to implement reducing the army on non-visible tiles from the snapshot here")

        newAndTemp = set(newTiles)
        for tile in map.players[enemyGeneral.player].tiles:
            if tile.player == enemyGeneral.player and tile.isTempFogPrediction:
                newAndTemp.add(tile)
        if len(newAndTemp) == 0:
            for tile in map.players[enemyGeneral.player].tiles:
                if tile.player == enemyGeneral.player and tile not in protectedFileVisibleTiles and not tile.isCity:
                    newAndTemp.add(tile)

        newAndTempOrdered = sorted(newAndTemp, key=lambda t: (t == enemyGeneral, 0 - enemyMap[t], get_player_land_dist(t)), reverse=True)
        if enemyGeneralTargetScore is not None:
            for tile in newAndTempOrdered:
                if countScoreEnemy.value >= enemyGeneralTargetScore:
                    break
                if tile in protectedFileVisibleTiles or tile.player != enemyGeneral.player:
                    continue
                logbook.info(f'attempting to increment en {tile}')
                while countScoreEnemy.value < enemyGeneralTargetScore:
                    countScoreEnemy.add(1)
                    tile.army += 1
            if countScoreEnemy.value < enemyGeneralTargetScore:
                fallbackEnemyTiles = SearchUtils.where(
                    map.pathable_tiles,
                    lambda t: t.player == enemyGeneral.player and not t.isCity)
                fallbackEnemyTiles.sort(key=lambda t: (t == enemyGeneral, 0 - enemyMap[t], get_player_land_dist(t)), reverse=True)
                for tile in fallbackEnemyTiles:
                    if countScoreEnemy.value >= enemyGeneralTargetScore:
                        break
                    logbook.info(f'attempting to increment en fallback {tile}')
                    while tile.player == enemyGeneral.player and countScoreEnemy.value < enemyGeneralTargetScore:
                        countScoreEnemy.add(1)
                        tile.army += 1

        while generalTargetScore is not None and countScoreGeneral.value < generalTargetScore:
            for tile in map.get_all_tiles():
                if tile.player == general.player and countScoreGeneral.value < generalTargetScore:
                    countScoreGeneral.add(1)
                    tile.army += 1

        while generalTargetScore is not None and countScoreGeneral.value < generalTargetScore:
            for tile in map.get_all_tiles():
                if tile.player == general.player and countScoreGeneral.value < generalTargetScore:
                    countScoreGeneral.add(1)
                    tile.army += 1

        while generalTargetScore is not None and countScoreGeneral.value < generalTargetScore:
            for tile in map.get_all_tiles():
                if tile.player == general.player and countScoreGeneral.value < generalTargetScore:
                    countScoreGeneral.add(1)
                    tile.army += 1

        if enemyGeneralTargetScore is not None and enemyGeneralTargetScore >= 0 and not respectPlayerVision:
            actualEnemyTiles = SearchUtils.where(map.pathable_tiles, lambda t: t.player == enemyGeneral.player)
            actualEnemyScore = sum(t.army for t in actualEnemyTiles)
            scoreOverflow = actualEnemyScore - enemyGeneralTargetScore
            if scoreOverflow > 0:
                finalDropCandidates = SearchUtils.where(
                    newTiles,
                    lambda t: t not in protectedFileVisibleTiles and t.player == enemyGeneral.player and not t.isGeneral and not t.isCity)
                finalDropCandidates.sort(key=lambda t: (t.army, get_player_land_dist(t), enemyMap[t]))
                for tile in finalDropCandidates:
                    if scoreOverflow <= 0:
                        break
                    logbook.info(f'attempting to reset extra en tile {tile}')
                    oldArmy = tile.army
                    map.reset_wrong_undiscovered_fog_guess(tile)
                    countTilesEnemy.add(-1)
                    scoreOverflow -= oldArmy

                finalTrimCandidates = SearchUtils.where(
                    actualEnemyTiles,
                    lambda t: t not in protectedFileVisibleTiles and t.army > 1 and not t.isGeneral and not t.isCity)
                finalTrimCandidates.sort(key=lambda t: (0 if t.isTempFogPrediction else 1, -t.army))
                for tile in finalTrimCandidates:
                    if scoreOverflow <= 0:
                        break
                    reduceBy = min(tile.army - 1, scoreOverflow)
                    tile.army -= reduceBy
                    scoreOverflow -= reduceBy

                if scoreOverflow > 0 and enemyGeneral not in protectedFileVisibleTiles and enemyGeneral.army > 1:
                    reduceBy = min(enemyGeneral.army - 1, scoreOverflow)
                    enemyGeneral.army -= reduceBy
                    scoreOverflow -= reduceBy

                if scoreOverflow > 0 and len(protectedFileVisibleTiles) == 0:
                    raise AssertionError(f"Enemy General {enemyGeneral.player} final score overflow {scoreOverflow} after full tile reconciliation to target score {enemyGeneralTargetScore}")

            countScoreEnemy.value = sum(t.army for t in map.pathable_tiles if t.player == enemyGeneral.player)

        # Handle score overflow for friendly player (general) - similar to enemy handling above
        # Tests/test_TestMapLoading.py::TestMapLoadingTests.test_fill_out_tiles_preserves_player_score_from_txtmap
        if generalTargetScore is not None and generalTargetScore >= 0 and not respectPlayerVision:
            actualFriendlyTiles = SearchUtils.where(map.pathable_tiles, lambda t: t.player == general.player)
            actualFriendlyScore = sum(t.army for t in actualFriendlyTiles)
            scoreOverflow = actualFriendlyScore - generalTargetScore
            if scoreOverflow > 0:
                # Only trim from fog tiles (tiles NOT in protectedFileVisibleTiles - that set holds the
                # tiles visible to the friendly team in the txtmap, which are untouchable ground truth).
                # Tests/test_TestMapLoading.py::TestMapLoadingTests.test_fill_out_tiles_preserves_player_score_from_txtmap
                trimCandidates = SearchUtils.where(
                    actualFriendlyTiles,
                    lambda t: t not in protectedFileVisibleTiles and t.army > 1 and not t.isGeneral and not t.isCity)
                trimCandidates.sort(key=lambda t: (0 if t.isTempFogPrediction else 1, -t.army))
                for tile in trimCandidates:
                    if scoreOverflow <= 0:
                        break
                    reducible = tile.army - 1
                    if reducible <= 0:
                        continue
                    reduceBy = min(reducible, scoreOverflow)
                    tile.army -= reduceBy
                    scoreOverflow -= reduceBy

                # If still overflow, try reducing general army - but ONLY if the general is not visible
                # file ground truth (a visible friendly general's army may never be altered).
                if scoreOverflow > 0 and general.army > 1 and general not in protectedFileVisibleTiles:
                    reduceBy = min(general.army - 1, scoreOverflow)
                    general.army -= reduceBy
                    scoreOverflow -= reduceBy

                # Note: If there's still overflow, we couldn't reconcile. This can happen in
                # test scenarios where the map is intentionally unbalanced. The validation
                # code at lines 480-483 will catch this if it's a real problem.
                # Tests/test_EnsurePlayerTilesAndScores.py relies on this being non-fatal.

            countScoreGeneral.value = sum(t.army for t in map.pathable_tiles if t.player == general.player)

        scores = map.scores
        scores[general.player] = Score(general.player, countScoreGeneral.value, countTilesGeneral.value, dead=False)
        scores[enemyGeneral.player] = Score(enemyGeneral.player, countScoreEnemy.value, countTilesEnemy.value, dead=False)

        map.clear_deltas_and_score_history()
        map.update_scores(scores)
        map.update(bypassDeltas=True)

    def generate_enemy_general_opposite_general(self, map: MapBase, general: Tile) -> Tile:
        map.generals[general.player] = general
        furthestTile = self.get_furthest_tile_from_general(map, general)
        furthestTile.player = (general.player + 1) % 2
        furthestTile.isGeneral = True
        map.generals[furthestTile.player] = furthestTile
        enemyGen = furthestTile
        return enemyGen

    def get_tile_differential(self, simHost: GameSimulatorHost, player: int = -1, otherPlayer: int = -1) -> int:
        """
        Returns the current tile differential, positive means player has more, negative means opp has more. Only works for 2 player games (not FFA with only 2 players left).

        @param simHost:
        @param player:
        @param otherPlayer:
        @return:
        """
        if player == -1:
            player = simHost.sim.sim_map.player_index

        if otherPlayer == -1:
            if simHost.sim.sim_map.remainingPlayers > 2:
                raise AssertionError("Must explicitly pass otherPlayer when remainingPlayers > 2")

            for playerObj in simHost.sim.sim_map.players:
                if playerObj.index == player:
                    continue
                if not playerObj.dead:
                    otherPlayer = playerObj.index

        pMap = simHost.get_player_map(player)
        pTiles = pMap.players[player].tileCount
        enTiles = pMap.players[otherPlayer].tileCount

        return pTiles - enTiles

    def get_city_differential(self, simHost: GameSimulatorHost, player: int = -1, otherPlayer: int = -1) -> int:
        """
        Returns the current tile differential, positive means player has more, negative means opp has more. Only works for 2 player games (not FFA with only 2 players left).

        @param simHost:
        @param player:
        @param otherPlayer:
        @return:
        """
        if player == -1:
            player = simHost.sim.sim_map.player_index

        if otherPlayer == -1:
            if simHost.sim.sim_map.remainingPlayers > 2:
                raise AssertionError("Must explicitly pass otherPlayer when remainingPlayers > 2")

            for playerObj in simHost.sim.sim_map.players:
                if playerObj.index == player:
                    continue
                if not playerObj.dead:
                    otherPlayer = playerObj.index

        pMap = simHost.get_player_map(player)
        pCities = pMap.players[player].cityCount
        enCities = pMap.players[otherPlayer].cityCount

        return pCities - enCities

    def assertTileDifferentialGreaterThan(self, minimum: int, simHost: GameSimulatorHost = None, reason: str | None = None):
        tileDiff = self.get_tile_differential(simHost)
        if simHost is None:
            simHost = self._sim_host
            if simHost is None:
                raise ValueError('simHost must be provided if self._sim_host is None (you havent called get_debug_render_bot yet)')
        if reason is not None:
            reason = f' {reason}'
        else:
            reason = ''
        self.assertGreater(tileDiff, minimum, f'expected tile differential to be greater than {minimum}, instead found {tileDiff}. {reason}')
        logbook.info(f'tile differential was {tileDiff} (> {minimum})')

    def assertEconDifferentialGreaterThan(self, minimum: int, simHost: GameSimulatorHost = None, reason: str | None = None, cityFactor: int = 25):
        if simHost is None:
            simHost = self._sim_host
            if simHost is None:
                raise ValueError('simHost must be provided if self._sim_host is None (you havent called get_debug_render_bot yet)')
        tileDiff = self.get_tile_differential(simHost)
        cityDiff = self.get_city_differential(simHost)
        totalDiff = tileDiff + cityDiff * cityFactor

        if reason is not None:
            reason = f' {reason}'
        else:
            reason = ''
        self.assertGreater(totalDiff, minimum, f'expected econ differential to be greater than {minimum}, instead found {totalDiff}. {reason}')
        logbook.info(f'total econ differential was {tileDiff} (> {minimum}) (tileDiff {tileDiff}, cityDiff {cityDiff} * 25)')

    def assertTileDifferentialLessThan(self, maximum: int, simHost: GameSimulatorHost = None, reason: str | None = None):
        if simHost is None:
            simHost = self._sim_host
            if simHost is None:
                raise ValueError('simHost must be provided if self._sim_host is None (you havent called get_debug_render_bot yet)')
        tileDiff = self.get_tile_differential(simHost)
        if reason is not None:
            reason = f' {reason}'
        else:
            reason = ''
        self.assertLess(tileDiff, maximum, f'expected tile differential to be less than {maximum}, instead found {tileDiff}. {reason}')
        logbook.info(f'tile differential was {tileDiff} (> {maximum})')

    def change_tile_to_mountain_xy(self, map: MapBase, x: int, y: int):
        """
        Does NOT preserve the players tile counts and army amounts (so does not move displaced army or tiles anywhere, simply drops the army on the tile and makes it a mountain).

        :param map:
        :param x:
        :param y:
        :return:
        """
        t = map.At(x, y)
        t.army = 0
        t.player = -1
        t.isMountain = True
        t.isObstacle = True
        t.isPathable = False
        t.isCity = False

    def move_enemy_general(
            self,
            map: MapBase,
            oldGeneral: Tile,
            newX: int,
            newY: int
    ) -> Tile:
        oldArm = oldGeneral.army
        enemyGeneral = map.At(newX, newY)
        enemyGeneral.army = oldArm
        enemyGeneral.player = oldGeneral.player
        enemyGeneral.isGeneral = True
        map.players[enemyGeneral.player].general = enemyGeneral
        map.generals[enemyGeneral.player] = enemyGeneral
        oldGeneral.isGeneral = False
        oldGeneral.army = 1
        return enemyGeneral

    def move_enemy_city(
            self,
            map: MapBase,
            oldX: int,
            oldY: int,
            newX: int,
            newY: int
    ) -> Tile:
        oldCity = map.At(oldX, oldY)
        oldArm = oldCity.army
        newCity = map.At(newX, newY)
        newArmOld = newCity.army
        newCity.army = oldArm
        newCity.player = oldCity.player
        newCity.isCity = True
        oldCity.isCity = False
        oldCity.isMountain = True
        newCity.isMountain = False
        oldCity.army = newArmOld
        return newCity

    def swap_tile_army_x_y(
            self,
            map: MapBase,
            oldX: int,
            oldY: int,
            newX: int,
            newY: int,
    ) -> Tile:
        oldTile = map.At(oldX, oldY)
        newTile = map.At(newX, newY)
        oldTile.player, newTile.player = newTile.player, oldTile.player
        oldTile.army, newTile.army = newTile.army, oldTile.army
        return newTile

    def update_tile_army_in_place(self, map: MapBase, tile: Tile, newArmy: int):
        """

        @param map:
        @param tile:
        @param newArmy:
        @return:
        """
        oldArmy = tile.army
        diff = newArmy - oldArmy
        inc = 1 if diff < 0 else -1

        while diff != 0:
            ogDiff = diff
            for t in map.players[tile.player].tiles:
                if diff == 0:
                    break
                if t == tile:
                    continue
                visible = SearchUtils.any_where(t.adjacents, lambda a: map.is_tile_friendly(a))
                if (map.is_tile_friendly(tile) or not visible) and t.army > 1:
                    t.army += inc
                    diff += inc
            if ogDiff == diff:
                raise AssertionError(f'unable to manipulate tiles, no tiles were able to be altered.')
        tile.army = newArmy

    def update_tile_player_preserving_player_army(self, map: MapBase, tile: Tile, newPlayer: int, newArmy: int):
        if tile.player != -1 and tile.player != newPlayer:
            raise NotImplementedError('havent implemented converting one players tiles to the others yet, as need to increase old players other army to compensate')

        tile.player = newPlayer
        self.update_tile_army_in_place(map, tile, newArmy)

    def add_lag_on_turns(self, simHost: GameSimulatorHost, lagTurns: typing.List[int], forPlayer: int | None = None):
        if forPlayer is None:
            forPlayer = simHost.sim.sim_map.player_index

        simHost.do_not_notify_bot_on_move_overrides = True

        def lag_inserter():
            if simHost.sim.sim_map.turn + 1 in lagTurns:
                simHost.queue_player_moves_str(forPlayer, 'None')

        simHost.run_between_turns(lag_inserter)

    def queue_all_other_players_leafmoves(self, simHost: GameSimulatorHost):
        for player in simHost.sim.sim_map.players:
            if not player.dead and player.index != simHost.sim.sim_map.player_index:
                simHost.queue_player_leafmoves(player.index)

    def run_army_flow_expansion(
            self,
            map: MapBase,
            general: Tile,
            enemyGeneral: Tile,
            turns: int,
            negativeTiles: typing.Set[Tile] | None = None,
            debugMode: bool = False,
            renderThresh: int = 10000,
            tileIslandSize: int | None = None,
            shouldRender: bool = True,
            timeLimit: float | None = None,
            method: FlowGraphMethod | None = None,
    ) -> typing.List[FlowExpansionPlanOption]:
        expander, opts = self.run_army_flow_expansion_and_get_expander(
            map,
            general,
            enemyGeneral,
            turns,
            negativeTiles,
            debugMode,
            renderThresh,
            tileIslandSize,
            shouldRender,
            timeLimit,
            method=method,
        )

        return opts

    def run_army_flow_expansion_and_get_expander(
            self,
            map: MapBase,
            general: Tile,
            enemyGeneral: Tile,
            turns: int,
            negativeTiles: typing.Set[Tile] | None = None,
            debugMode: bool = False,
            renderThresh: int = 10000,
            tileIslandSize: int | None = None,
            shouldRender: bool = True,
            timeLimit: float | None = None,
            method: FlowGraphMethod | None = None,
    ) -> typing.Tuple[ArmyFlowExpanderV2, typing.List[FlowExpansionPlanOption]]:
        expander, optCollection = self.run_army_flow_expansion_and_get_expander_and_collection(
            map,
            general,
            enemyGeneral,
            turns,
            negativeTiles,
            debugMode,
            renderThresh,
            tileIslandSize,
            shouldRender,
            timeLimit,
            method,
        )
        return expander, optCollection.expansion_options

    def run_army_flow_expansion_and_get_expander_and_collection(
            self,
            map: MapBase,
            general: Tile,
            enemyGeneral: Tile,
            turns: int,
            negativeTiles: typing.Set[Tile] | None = None,
            debugMode: bool = False,
            renderThresh: int = 10000,
            tileIslandSize: int | None = None,
            shouldRender: bool = True,
            timeLimit: float | None = None,
            method: FlowGraphMethod | None = None,
    ) -> typing.Tuple[ArmyFlowExpanderV2, FlowExpansionPlanOptionCollection]:
        cutoffTime = None
        if timeLimit is not None:
            cutoffTime = time.perf_counter() + timeLimit
        start = time.perf_counter()
        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis, averageTileIslandSize=tileIslandSize)
        builder.recalculate_tile_islands(enemyGeneral)
        GatherDebug.USE_DEBUG_ASSERTS = True

        # if debugMode:
        #     self.render_tile_islands(map, builder)

        perfTimer = PerformanceTimer()
        perfTimer.begin_move(map.turn)
        expander = ArmyFlowExpanderV2(map, perfTimer)
        if method is not None:
            expander.method = method
        expander.friendlyGeneral = general
        expander.enemyGeneral = enemyGeneral
        expander.debug_render_capture_count_threshold = renderThresh
        expander.log_debug = debugMode
        expander.use_debug_asserts = debugMode
        # expander.use_debug_asserts = False
        # expander.log_debug = False
        # expander.use_min_cost_flow_edges_only = False

        renderAll = False
        # renderAll = True
        # expander.use_all_pairs_visited = True

        optCollection = expander.get_expansion_options(
            islands=builder,
            asPlayer=general.player,
            targetPlayer=enemyGeneral.player,
            turns=turns,
            boardAnalysis=analysis,
            territoryMap=None,
            negativeTiles=negativeTiles,
            cutoffTime=cutoffTime,
        )

        self.assertNoDuplicateTileUse(optCollection.expansion_options)

        logbook.info(f'full islands + expand completed in {time.perf_counter() - start:.5f}s in total.')

        if debugMode and shouldRender:
            self.render_flow_expansion_debug(expander, optCollection, renderAll, turnsLimit=turns)
        return expander, optCollection

    def assertNoDuplicateTileUse(self, opts: typing.List[GatherCapturePlan]):
        visited = set()
        dupes = []
        for plan in opts:
            dupesThisSet = []
            for t in plan.tileSet:
                if t in visited:
                    dupesThisSet.append(t)

            visited.update(plan.tileSet)
            if dupesThisSet:
                dupes.append(f'plan {plan} duplicated {'|'.join([str(t) for t in dupesThisSet])}')

        if len(dupes) > 0:
            self.fail(f'found {len(dupes)} plans with duplicated tiles in plan options:\r\n  {"\r\n  ".join(dupes)}')

    def render_flow_expansion_debug(self, expander: ArmyFlowExpanderV2, optCollection: FlowExpansionPlanOptionCollection, renderAll: bool, turnsLimit: int = 100):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        map = expander.map
        builder: TileIslandBuilder = expander.island_builder
        vi = self.get_renderable_view_info(map)
        enemyGeneral = expander.enemyGeneral
        general = expander.friendlyGeneral
        opts = optCollection.expansion_options

        # expander.ensure_flow_graph_exists(builder)

        optsSorted = sorted(opts, key=lambda opt: (opt.length, opt.econValue), reverse=True)

        bestOpts = []
        if not renderAll:
            try:
                bestOpt = next(filter(lambda opt: opt.length > turnsLimit // 4 and opt.length <= turnsLimit, optsSorted))
            except:
                try:
                    bestOpt = next(filter(lambda opt: opt.length > turnsLimit // 8 and opt.length <= turnsLimit, optsSorted))
                except:
                    try:
                        bestOpt = next(filter(lambda opt: opt.length > 3 and opt.length <= turnsLimit, optsSorted))
                    except:
                        bestOpt = optsSorted[0]

            logbook.info(f'best opt {bestOpt}')
            bestOpts = [bestOpt]
        else:
            pass
            # for supersetPlan in optCollection.superset_flow_plans:
            #     bestOpts.append(supersetPlan)
            # visited = set()
            # for tile in map.get_all_tiles():
            #     plan = optCollection.flow_plan_supersets_by_tile.raw[tile.tile_index]
            #     if plan is not None and plan not in visited:
            #         visited.add(plan)
            #         bestOpts.append(plan)

        targetPlayer = next(iter(map.players), lambda p: p.team == expander.target_team).index
        cumulative = 0.0
        cumulativeTurns = 0
        largestGath = 0
        enCapped = 0
        neutCapped = 0
        for opt in optCollection.expansion_options:
            cumulative += opt.econValue
            cumulativeTurns += opt.length
            largestGath = max(opt.gathered_army, largestGath)
            enCapped += sum(1 if t.player == targetPlayer else 0 for t in opt.tileList)
            neutCapped += sum(1 if t.player == -1 else 0 for t in opt.tileList)

        for bestOpt in bestOpts:
            vi.add_info_line(str(bestOpt) + '   ' + '|'.join(f'{t.x},{t.y}' for t in bestOpt.tileList))
            ArmyFlowExpander.add_flow_expansion_option_to_view_info(map, bestOpt, general.player, targetPlayer, vi)

        vi.add_info_line(f'-- turns: {cumulativeTurns}/{turnsLimit}, econ {cumulative:.3f}, enCaps: {enCapped}, neutCaps: {neutCapped}, optCount: {len(optCollection.expansion_options)}, largestGath: {largestGath} --')

        for opt in sorted(optCollection.expansion_options, key=lambda opt: (opt.econValue / opt.length, opt.length), reverse=True):
            vi.add_info_line(str(opt) + '   ' + '|'.join(f'{t.x},{t.y}' for t in opt.tileList))
            if enemyGeneral is not None:
                ArmyFlowExpander.add_flow_expansion_option_to_view_info(map, opt, general.player, enemyGeneral.player, vi)

        flowGraph = expander.flow_graph
        if flowGraph is not None:
            ArmyFlowExpander.add_flow_graph_to_view_info(flowGraph, vi, lastRun=expander.last_run)

        builder.add_tile_islands_to_view_info(vi, printIslandInfoLines=True, renderIslandNames=True)

        self.render_view_info(map, vi)

    def a_b_test(
            self,
            numRuns: int,
            configureA: typing.Callable[[EklipZBot], None],
            configureB: typing.Callable[[EklipZBot], None] | None = None,
            debugMode: bool = False,
            mapFile: str | typing.List[str] | None = None,
            debugModeTurnTime: float = 0.1,
            debugModeRenderAllPlayers: bool = False,
            noCities: bool | None = None,
            noFileWrites: bool = True
    ):
        """
        run numRuns games on a map flipping general spawns each time, and asserts that A beat B most of the time.
        Always outputs the final results at the end.
        Takes a config function for A and optional config function for B.
        If debugMode = True will attach a viewer to A.

        @param numRuns:
        @param configureA:
        @param configureB:
        @param debugMode:
        @param mapFile: If none, will cycle fairly between a set of symmetric maps.
        @param noCities: If True, all cities will be converted to mountains. By emptyVal it will be 50-50 whether the map has cities or not.
        @return:
        """
        mapFiles = [
            'SymmetricTestMaps/even_playground_map_small__left_right.txtmap',
            'SymmetricTestMaps/even_playground_map_small__top_left_bot_right.txtmap',
            'SymmetricTestMaps/even_playground_map_small__top_right_bot_left.txtmap',
        ]
        if isinstance(mapFile, str):
            mapFiles = [mapFile]
        elif isinstance(mapFile, list):
            mapFiles = mapFile

        curMapFile = mapFiles[0]

        minGameDurationToCount = 125

        aWins = 0
        bWins = 0
        aDroppedMoves = 0
        bDroppedMoves = 0
        for i in range(numRuns):
            a = i % 2
            b = (a + 1) % 2

            banCitiesThisIter = noCities

            # randomize maps every time we do a mirrored set of matches
            if a == 0:
                curMapFile = random.choice(mapFiles)
                if banCitiesThisIter is None:
                    banCitiesThisIter = random.choice([True, False])

            try:
                lastWinTurns = 0
                winner = -1
                simHost: GameSimulatorHost | None = None
                while lastWinTurns < minGameDurationToCount:
                    try:
                        self.stop_capturing_logging()
                    except:
                        pass
                    map, general, enemyGen = self.load_map_and_generals(curMapFile, 1, fill_out_tiles=False)
                    map.usernames[a] = 'a'
                    map.usernames[b] = 'b'
                    self.reset_map_to_just_generals(map)

                    if banCitiesThisIter:
                        for tile in map.get_all_tiles():
                            if tile.isCity:
                                map.convert_tile_to_mountain(tile)

                    self.enable_search_time_limits_and_disable_debug_asserts()

                    playerToRender = a
                    if debugMode and debugModeRenderAllPlayers:
                        playerToRender = -2
                    simHost = GameSimulatorHost(map, player_with_viewer=playerToRender, respectTurnTimeLimitToDropMoves=True)
                    aBot = simHost.get_bot(a)
                    bBot = simHost.get_bot(b)

                    aBot.no_file_logging = noFileWrites
                    bBot.no_file_logging = noFileWrites

                    configureA(aBot)
                    if configureB is not None:
                        configureB(bBot)

                    simHost.sim.ignore_illegal_moves = True
                    base.client.map.ENABLE_DEBUG_ASSERTS = False
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=debugModeTurnTime, turns=700)
                    lastWinTurns = simHost.sim.turn
                    if lastWinTurns < minGameDurationToCount:
                        self.begin_capturing_logging()
                        logbook.info(f'replaying short game turns {simHost.sim.turn} (won by {"a" if winner == a else "b"}={winner})')
                        self.stop_capturing_logging()

                if a == winner:
                    aWins += 1
                elif b == winner:
                    bWins += 1
                else:
                    raise AssertionError(f"wtf, winner was {str(winner)}")
                self.begin_capturing_logging()
                aLastDropped = simHost.dropped_move_counts_by_player[a]
                bLastDropped = simHost.dropped_move_counts_by_player[b]
                aDroppedMoves += aLastDropped
                bDroppedMoves += bLastDropped
                logbook.info(f'aWins: {aWins}, bWins: {bWins} (games {aWins + bWins}), aDropped {aLastDropped} total {aDroppedMoves}, bDropped {bLastDropped} total {bDroppedMoves}')
                self.stop_capturing_logging()
            except:
                self.begin_capturing_logging()
                logbook.info(f'error: {traceback.format_exc()}')
                try:
                    self.stop_capturing_logging()
                except:
                    pass
                pass

        aIndicator = 'A--'
        if aWins > bWins:
            aIndicator = 'A++'

        self.begin_capturing_logging()
        msg = f'{aIndicator} | A won {aWins} times, B won {bWins} times out of {numRuns} games ({numRuns - aWins - bWins} errors?)'
        logbook.info(msg)

        self.assertGreater(aWins, bWins, msg)

    def _generate_enemy_gen(self, map: MapBase, gameData: typing.Dict[str, str], player: int | None, isTargetPlayer: bool = False):
        chars = TextMapLoader.get_player_char_index_map()

        enemyGen: Tile | None = None
        if player is not None:
            if map.generals[player] is not None:
                enemyGen = map.generals[player]
            elif isTargetPlayer and 'targetPlayerExpectedGeneralLocation' in gameData:
                x, y = gameData['targetPlayerExpectedGeneralLocation'].split(',')
                enemyGen = map.At(int(x), int(y))
            elif f'{chars[player]}_bot_general_approx' in gameData:
                x, y = gameData[f'{chars[player]}_bot_general_approx'].split(',')
                enemyGen = map.At(int(x), int(y))

        if enemyGen is None:
            enemyGens = list(filter(lambda gen: gen is not None and (gen.player == player or (player is None and gen.player != map.player_index)), map.generals))
            if len(enemyGens) > 0:
                enemyGen = enemyGens[0]

        if enemyGen is None and player is not None:
            tileProx = MapMatrix(map, 0)
            for tile in map.get_all_tiles():
                if tile.player == player:
                    def incrementer(t, dist):
                        tileProx[t] += 1
                    SearchUtils.breadth_first_foreach_dist_fast_incl_neut_cities(map, [tile], 4, incrementer)
            maxTile = None

            # make this consistent, but 'random'. NEVER CHANGE THIS or it could impact tests.
            tiles = [t for t in sorted(map.get_all_tiles(), key=lambda t: (t.x ^ t.y) ^ (3 * t.x - t.y) ^ (t.y >> 3))]
            for tile in tiles:
                if tile.isObstacle:
                    continue
                if tile.player != player and tile.player != -1:
                    continue
                if SearchUtils.any_where(tile.adjacents, lambda t: map.is_tile_friendly(t)):
                    continue

                skip = False
                for gen in map.generals:
                    if gen is None:
                        continue
                    if map.is_player_on_team_with(player, gen.player):
                        if map.distance_mapper.get_distance_between(gen, tile) < 4:
                            skip = True
                            break
                    else:
                        if map.distance_mapper.get_distance_between(gen, tile) < 9:
                            skip = True
                            break
                if skip:
                    continue
                if maxTile is None or tileProx[maxTile] < tileProx[tile]:
                    maxTile = tile
            enemyGen = maxTile
            if player is not None:
                enemyGen.player = player

        if enemyGen is None:
            raise AssertionError("Unable to produce an enemy general from given map data file...")

        if not enemyGen.isGeneral:
            if player is not None:
                enemyGen.player = player
            enemyGen.isGeneral = True
            # A live general is never simultaneously a city. If the chosen general location was a
            # predicted fog city in the txtmap (e.g. bC at targetPlayerExpectedGeneralLocation), leaving
            # isCity set would double-count it in Player.cityCount (general +1 AND city +1).
            # Tests/test_TestMapLoading.py::TestMapLoadingTests.test_fill_out_tiles_preserves_enemy_city_count
            enemyGen.isCity = False
            if enemyGen.army == 0:
                enemyGen.army = 1

        map.generals[enemyGen.player] = enemyGen
        map.players[enemyGen.player].general = enemyGen

        return enemyGen

    def get_interceptor(self, map: MapBase, general: Tile, enemyGeneral: Tile, useDebugLogging: bool = True) -> ArmyInterceptor:
        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral)

        self.begin_capturing_logging()
        interceptor = ArmyInterceptor(
            map,
            analysis,
            useDebugLogging=useDebugLogging,
            useV2Interception=self.use_v2_interception)
        return interceptor

    def get_interception_plan(
            self,
            map: MapBase,
            general: Tile,
            enemyGeneral: Tile,
            enTile: Tile | None = None,
            turnsLeftInCycle: int = -1,
            useDebugLogging: bool = True,
            additionalPath: str | None = None,
            justCityAndGeneralThreats: bool = False,
            fromTile: Tile | None = None
    ) -> ArmyInterception:
        """

        @param map:
        @param general:
        @param enemyGeneral:
        @param enTile: If not provided, the largest visible enemy tile will be used.
        @param turnsLeftInCycle:
        @param useDebugLogging:
        @param additionalPath: string path if provided to guarantee the enTile includes some path that may not get auto-detected, if behavior is not reproing.
        @param justCityAndGeneralThreats:
        @param fromTile: the tile the enemy tile just moved from (important sometimes in intercepts). If not provided, will try to autodetect the from tile based on nearby 1's or 2's.
        @return:
        """
        if turnsLeftInCycle == -1:
            turnsLeftInCycle = 50 - map.turn % 50

        addlPath = None
        if additionalPath is not None:
            addlPath = Path.from_string(map, additionalPath)
            addlPath.start.tile.lastMovedTurn = map.turn - 1

        if enTile is None:
            enTile = max(map.get_all_tiles(), key=lambda t: t.army if t.player == enemyGeneral.player else 0)
        if fromTile is None:
            potentialFroms = SearchUtils.where(enTile.movableNoObstacles, lambda t: t.player == enTile.player and (t.army == 1 or (map.is_army_bonus_turn and t.army == 2)))
            if len(potentialFroms) > 1:
                for potFrom in potentialFroms.copy():
                    potentialFromFroms = SearchUtils.where(potFrom.movableNoObstacles, lambda t: t != enTile and t not in potentialFroms and t.player == enTile.player and (t.army == 1 or ((map.turn - 1) % 50 in [49, 0] and t.army == 2)))
                    if len(potentialFromFroms) == 0:
                        potentialFroms.remove(potFrom)
                    if len(potentialFroms) == 1:
                        break
            if potentialFroms:
                fromTile = potentialFroms[0]

        # dangerAnalyzer = DangerAnalyzer(map)
        # dangerAnalyzer.analyze([general], 40, {})

        if fromTile is not None:
            enTile.delta.fromTile = fromTile

        targets = [general]
        targets.extend(map.players[general.player].cities)
        negs = set(targets)
        # allow pathing through our tiles
        for tile in map.get_all_tiles():
            if map.is_tile_friendly(tile) and tile.army > 10:
                negs.add(tile)

        negsToSend = None
        if map.modifiers_by_id[MODIFIER_DEFENSELESS]:
            negsToSend = {general}

        paths = ArmyTracker.get_army_expected_path(map, Army(enTile), general, targets, negativeTiles=negsToSend)

        self.begin_capturing_logging()

        if addlPath is not None:
            paths.append(addlPath)

        actualPaths = []
        for path in paths:
            path.start.tile.lastMovedTurn = map.turn - 1
            if path.tail.tile not in targets and justCityAndGeneralThreats:
                continue
            actualPaths.append(path)

        plan = self._get_interception_plan_from_paths(enemyGeneral, general,  map, actualPaths, turnsLeftInCycle, useDebugLogging)

        return plan

    def get_interception_plan_from_paths(self, map: MapBase, general: Tile, enemyGeneral: Tile, paths: typing.List[str], turnsLeftInCycle: int = -1, useDebugLogging: bool = True) -> ArmyInterception:
        if turnsLeftInCycle == -1:
            turnsLeftInCycle = 50 - map.turn % 50

        addlPaths = []
        for path in paths:
            realPath = Path.from_string(map, path)
            addlPaths.append(realPath)

        plan = self._get_interception_plan_from_paths(enemyGeneral, general, map, addlPaths, turnsLeftInCycle, useDebugLogging)

        return plan

    def _get_interception_plan_from_paths(self, enemyGeneral, general, map, paths, turnsLeftInCycle, useDebugLogging):
        threats = []
        for path in paths:
            if SearchUtils.any_where(threats, lambda t: str(t.path) == str(path)):
                continue
            threat = self.build_threat(map, path)
            threats.append(threat)

        self.assertGreater(len(threats), 0)

        interceptor = self.get_interceptor(
            map,
            general,
            enemyGeneral,
            useDebugLogging)

        threatTile: Tile = threats[0].path.start.tile
        threatTile.lastMovedTurn = map.turn

        blockingTiles = interceptor.get_intercept_blocking_tiles_for_split_hinting(threatTile, {threatTile: threats})

        if len(blockingTiles) > 0:
            logbook.info(f'for threat {str(threatTile)}, blocking tiles were {"  ".join([str(v) for v in blockingTiles.values()])}')

        if len(threats) == 0:
            raise AssertionError('No threat found')

        plan = interceptor.get_interception_plan(threats, turnsLeftInCycle=turnsLeftInCycle, otherThreatsBlockingTiles=blockingTiles)

        return plan

    def get_best_intercept_option_path_values(self, plan: ArmyInterception, maxDepth=200, chooseHighestVtOverMostRecaptures: bool = False) -> typing.Tuple[int, int, Path]:
        """Returns value, effectiveTurns, path"""
        res = self.get_best_intercept_option_path_values_or_none(plan, maxDepth, chooseHighestVtOverMostRecaptures)

        if res is None:
            self.fail(f'Expected an intercept option to be found, but none was found.')

        return res

    def get_longest_flow_expansion_option(self, plans: typing.List[FlowExpansionPlanOption]) -> FlowExpansionPlanOption:
        maxOpt = max(plans, key=lambda o: o.length)
        return maxOpt

    def get_best_flow_expansion_option(self, plans: typing.List[FlowExpansionPlanOption]) -> FlowExpansionPlanOption:
        maxOpt = max(plans, key=lambda o: (o.econValue / o.length, o.length))
        return maxOpt

    def get_best_intercept_option_path_values_or_none(self, plan: ArmyInterception, maxDepth=200, chooseHighestVtOverMostRecaptures: bool = False) -> typing.Tuple[int, int, Path] | None:
        """Returns value, effectiveTurns, path"""
        if plan is None:
            return None

        bestOpt = None
        bestOptAmt = 0
        bestOptDist = 0
        bestVt = 0
        for dist, option in plan.intercept_options.items():
            if dist > maxDepth:
                continue
            val = option.econValue
            path = option.path
            vt = val/dist if chooseHighestVtOverMostRecaptures else val
            if vt > bestVt:
                logbook.info(f'NEW BEST INTERCEPT OPT {val:.2f}/{dist} -- {str(path)}')
                bestOpt = path
                bestOptAmt = val
                bestOptDist = dist
                bestVt = vt

        if bestOpt is None:
            return None

        return bestOptAmt, bestOptDist, bestOpt

    def get_best_intercept_option(self, plan: ArmyInterception, maxDepth=200, chooseHighestVtOverMostRecaptures: bool = False) -> InterceptionOptionInfo:
        """Returns value, effectiveTurns, path"""
        bestOpt = None
        bestVt = 0
        for dist, option in plan.intercept_options.items():
            if dist > maxDepth:
                continue
            val = option.econValue
            path = option.path
            vt = val/dist if chooseHighestVtOverMostRecaptures else val
            if vt > bestVt:
                logbook.info(f'NEW BEST INTERCEPT OPT {val:.2f}/{dist} -- {str(path)}')
                bestOpt = option
                bestVt = vt

        return bestOpt

    def assert_no_best_intercept_option(self, plan: ArmyInterception, maxDepth=200, chooseHighestVtOverMostRecaptures: bool = False):
        """Returns value, effectiveTurns, path"""
        res = self.get_best_intercept_option_path_values_or_none(plan, maxDepth, chooseHighestVtOverMostRecaptures)

        if res is not None:
            bestOptAmt, bestOptDist, bestOpt = res
            self.fail(f'Expected NO best intercept option, instead found bestOptAmt {bestOptAmt}, bestOptDist {bestOptDist}, bestOpt {bestOpt}')

    def assert_no_intercept_option_by_coords(
            self,
            plan: ArmyInterception,
            xStart: int | None = None,
            yStart: int | None = None,
            xEnd: int | None = None,
            yEnd: int | None = None,
            chooseHighestVtOverMostRecaptures: bool = False,
            message: str | None = None):
        opt = None
        optAmt = 0
        optDist = 0
        maxVt = -1000

        for dist, option in plan.intercept_options.items():
            val = option.econValue
            path = option.path
            if xStart is not None and path.start.tile.x != xStart:
                continue
            if yStart is not None and path.start.tile.y != yStart:
                continue
            if xEnd is not None and path.tail.tile.x != xEnd:
                continue
            if yEnd is not None and path.tail.tile.y != yEnd:
                continue

            vt = val/dist if chooseHighestVtOverMostRecaptures else val
            if vt > maxVt:
                logbook.info(f'FOUND INTERCEPT OPT {val}/{dist} -- {str(path)}')
                opt = path
                optAmt = val
                optDist = dist
                maxVt = vt

        if opt is not None:
            self.fail(f'Expected NO intercept option starting {xStart if xStart else "any"},{yStart if yStart else "any"}-->{xEnd if xEnd else "any"},{yEnd if yEnd else "any"}, instead found optAmt {optAmt}, optDist {optDist}, opt {opt}')

    def get_interceptor_path_by_coords(
            self,
            plan: ArmyInterception,
            xStart: int | None = None,
            yStart: int | None = None,
            xEnd: int | None = None,
            yEnd: int | None = None,
            chooseHighestVtOverMostRecaptures: bool = False,
            returnNoneIfNotFound: bool = False
    ) -> typing.Tuple[Path | None, int, int]:
        """
        Returns Path, value, turnsUsed if a path is found that starts and ends at those positions

        @param plan:
        @param xStart:
        @param yStart:
        @param xEnd:
        @param yEnd:
        @return:
        """

        bestOpt = None
        bestOptAmt = 0
        bestOptDist = 0
        maxVt = -1000

        for dist, option in plan.intercept_options.items():
            val = option.econValue
            path = option.path
            if xStart is not None and path.start.tile.x != xStart:
                continue
            if yStart is not None and path.start.tile.y != yStart:
                continue
            if xEnd is not None and path.tail.tile.x != xEnd:
                continue
            if yEnd is not None and path.tail.tile.y != yEnd:
                continue

            vt = val/dist if chooseHighestVtOverMostRecaptures else val
            if vt > maxVt:
                logbook.info(f'NEW BEST INTERCEPT OPT {val:.2f}/{dist} -- {str(path)}')
                bestOpt = path
                bestOptAmt = val
                bestOptDist = dist
                maxVt = vt

        if bestOpt is None and not returnNoneIfNotFound:
            self.fail(f'No intercept option found for xStart {xStart}, yStart {yStart}, xEnd {xEnd}, yEnd {yEnd}')

        return bestOpt, bestOptAmt, bestOptDist

    def get_interceptor_option_by_coords(
            self,
            plan: ArmyInterception,
            xStart: int | None = None,
            yStart: int | None = None,
            xEnd: int | None = None,
            yEnd: int | None = None,
            chooseHighestVtOverMostRecaptures: bool = False
    ) -> InterceptionOptionInfo:
        """
        Returns Path, value, turnsUsed if a path is found that starts and ends at those positions

        @param plan:
        @param xStart:
        @param yStart:
        @param xEnd:
        @param yEnd:
        @return:
        """

        bestOpt = self.get_interceptor_option_by_coords_or_none(plan, xStart, yStart, xEnd, yEnd, chooseHighestVtOverMostRecaptures)

        if bestOpt is None:
            self.fail(f'No intercept option found for xStart {xStart}, yStart {yStart}, xEnd {xEnd}, yEnd {yEnd}')

        return bestOpt

    def get_interceptor_option_by_coords_or_none(
            self,
            plan: ArmyInterception,
            xStart: int | None = None,
            yStart: int | None = None,
            xEnd: int | None = None,
            yEnd: int | None = None,
            chooseHighestVtOverMostRecaptures: bool = False
    ) -> InterceptionOptionInfo | None:
        """
        Returns Path, value, turnsUsed if a path is found that starts and ends at those positions

        @param plan:
        @param xStart:
        @param yStart:
        @param xEnd:
        @param yEnd:
        @return:
        """

        bestOpt = None
        bestOptAmt = 0
        bestOptDist = 0
        maxVt = -1000

        for dist, option in plan.intercept_options.items():
            val = option.econValue
            path = option.path
            if xStart is not None and path.start.tile.x != xStart:
                continue
            if yStart is not None and path.start.tile.y != yStart:
                continue
            if xEnd is not None and path.tail.tile.x != xEnd:
                continue
            if yEnd is not None and path.tail.tile.y != yEnd:
                continue

            vt = val/dist if chooseHighestVtOverMostRecaptures else val
            if vt > maxVt:
                logbook.info(f'NEW BEST INTERCEPT OPT {val:.2f}/{dist} -- {option}')
                bestOpt = option
                maxVt = vt

        return bestOpt

    def render_gather_capture_plan(
            self,
            map: MapBase,
            plan: Gather.GatherCapturePlan,
            player: int = -1,
            targetPlayer: int = -1,
            info: str | None = None,
            gatherMatrix: MapMatrixInterface[float] | None = None,
            captureMatrix: MapMatrixInterface[float] | None = None,
            valueMatrix: MapMatrixInterface[float] | None = None,
            armyCostMatrix: MapMatrixInterface[float] | None = None
    ):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        viewInfo = self.get_renderable_view_info(map)
        if player == -1:
            player = map.player_index

        if info is None:
            info = f'gcp {plan}'

        for tile in map.get_all_tiles():
            if gatherMatrix:
                viewInfo.midRightGridText.raw[tile.tile_index] = f'g{str(round(gatherMatrix.raw[tile.tile_index], 2)).lstrip("0").replace("-0", "-")}'
            if captureMatrix:
                viewInfo.bottomMidRightGridText.raw[tile.tile_index] = f'c{str(round(captureMatrix.raw[tile.tile_index], 2)).lstrip("0").replace("-0", "-")}'
            if valueMatrix:
                viewInfo.bottomRightGridText.raw[tile.tile_index] = f'v{str(round(valueMatrix.raw[tile.tile_index], 3)).lstrip("0").replace("-0", "-")}'
            if armyCostMatrix:
                viewInfo.bottomLeftGridText.raw[tile.tile_index] = f'a{str(round(armyCostMatrix.raw[tile.tile_index], 1)).lstrip("0").replace("-0", "-")}'

        if targetPlayer == -1:
            for t in plan.tileSet:
                if t.player != -1 and not map.is_tile_on_team_with(t, player):
                    targetPlayer = t.player
                    break

        ArmyFlowExpander.add_flow_expansion_option_to_view_info(map, plan, player, tgPlayer=targetPlayer, viewInfo=viewInfo)

        self.render_view_info(map, viewInfo, info)

    def render_intercept_plan(self, map: MapBase, plan: ArmyInterception, colorIndex: int = 0, renderIndividualAnalysis: bool = False, viewInfoMod: typing.Callable[[ViewInfo], None] | None = None):
        if self.GLOBAL_BYPASS_RENDERING:
            return

        viewInfo = self.get_renderable_view_info(map)
        targetStyle = TargetStyle(colorIndex + 2)

        if renderIndividualAnalysis:
            for threat in plan.threats:
                self.render_army_analyzer(map, threat.armyAnalysis, [threat.path])

        for tile, interceptInfo in plan.common_intercept_chokes.items():
            viewInfo.add_targeted_tile(tile, targetStyle, radiusReduction=11 - colorIndex)

            viewInfo.bottomMidRightGridText[tile] = f'cw{interceptInfo.max_choke_width}'

            viewInfo.bottomMidLeftGridText[tile] = f'ic{interceptInfo.max_intercept_turn_offset}'

            viewInfo.bottomLeftGridText[tile] = f'it{interceptInfo.max_delay_turns}'

            viewInfo.midRightGridText[tile] = f'im{interceptInfo.max_extra_moves_to_capture}'


        for tile in plan.middlest_intercept_tiles:
            viewInfo.add_targeted_tile(tile, TargetStyle.ORANGE)

        viewInfo.add_info_line('LEGEND:')
        viewInfo.add_info_line('  cw: = choke width')
        viewInfo.add_info_line('  ic: = intercept choke distance (the difference between worst case and best case intercept pathing for an army reaching this tile as early as opp could)')
        viewInfo.add_info_line('  it: = intercept turn (which turn in the intercept the tile must be reached by to guarantee a 2-move-intercept-capture assuming the opp moved this way)')
        viewInfo.add_info_line('  im: = intercept moves (worst case moves to achieve the intercept capture, worst case, assuming opp moves along shortest path)')

        viewInfo.add_info_line(f'  yellow<->orangey: considered threats')
        for i, threat in enumerate(plan.threats):
            color = ViewInfo.get_color_from_target_style(TargetStyle.YELLOW)
            viewInfo.color_path(PathColorer(
                threat.path,
                color[0] + 20 * i,
                90 + 10 * i,
                0 + 15 * i,
                alpha=255
            ))

        viewInfo.add_info_line(f'  purpley: ignored threats')
        for i, threat in enumerate(plan.ignored_threats):
            color = ViewInfo.get_color_from_target_style(TargetStyle.YELLOW)
            viewInfo.color_path(PathColorer(
                threat.path,
                color[0] + 20 * i,
                180 - 10 * i,
                70 + 15 * i,
                alpha=150
            ))

        viewInfo.add_info_line(f'  bright yellow: best threat')
        viewInfo.add_info_line(f'    ^ {plan.best_enemy_threat}')

        viewInfo.color_path(PathColorer(
            plan.best_enemy_threat.threat.path,
            255,
            255,
            0,
            alpha=255
        ), renderOnBottom=False)

        maxValPerTurn = 0
        maxValTurnPath = None
        maxOpt = None
        viewInfo.add_info_line(f'  teal shades: intercepts')
        viewInfo.add_info_line(f'  green: best intercept')
        viewInfo.add_info_line(f'')  # Line break for visual pleasure
        for dist, opt in plan.intercept_options.items():
            val = opt.econValue
            path = opt.path
            valPerTurn = val / dist
            maxStr = ''
            if valPerTurn > maxValPerTurn:
                maxValPerTurn = valPerTurn
                maxValTurnPath = path
                maxStr = 'NEW MAX '
                maxOpt = opt

            # opt1, opt2 = str(opt).split(', path ')
            # viewInfo.add_info_line(f'dist {dist} @{plan.target_tile}: {opt1}')
            # viewInfo.add_info_line(f'   {maxStr} {opt2}')
            optStr = str(opt)
            viewInfo.add_info_line(f'dist {dist} @{plan.target_tile}: {optStr}')
            viewInfo.add_info_line(f'   {maxStr}')
            viewInfo.color_path(PathColorer(
                path,
                10,
                255,
                255,
                alpha=150
            ))

        if maxOpt is not None:
            viewInfo.color_path(PathColorer(
                maxValTurnPath,
                55,
                255,
                55,
                alpha=255
            ), renderOnBottom=False)

        if viewInfoMod:
            viewInfoMod(viewInfo)

        self.render_view_info(map, viewInfo, f'intercept {maxOpt}')

    def assertInterceptChokeTileMoves(self, plan: ArmyInterception, map: MapBase, x: int, y: int, w: int):
        tile = map.At(x, y)
        self.assertIn(tile, plan.common_intercept_chokes, f'Expected {str(tile)} to be in chokes, but wasnt.')
        val = plan.common_intercept_chokes[tile]
        self.assertEqual(w, val, f'Expected choke {str(tile)} to be {w} but was {val}')

    def assertNotInterceptChoke(self, plan: ArmyInterception, map: MapBase, x: int, y: int):
        tile = map.At(x, y)
        val = plan.common_intercept_chokes.get(tile, -10)
        if val != -10:
            self.fail(f'Expected {str(tile)} NOT to be in chokes, instead found val {val}.')

    def build_threat(self, map: MapBase, path: Path) -> ThreatObj:
        threatType = ThreatType.Econ

        if path.tail.tile.isCity or path.tail.tile.isGeneral:  # ) and path.value > 0
            threatType = ThreatType.Kill
        analysis = ArmyAnalyzer.build_from_path(map, path)

        saveTile = None
        if len(path.tileList) > 1 and analysis.is_choke(path.tail.prev.tile):
            saveTile = path.tail.prev.tile

        threat = ThreatObj(path.length - 1, path.value, path, threatType, saveTile, analysis)
        threat.path.start.tile.lastMovedTurn = map.turn - 1

        return threat

    def get_tiles_capped_on_50_count_and_reset_map(self, map, general, toTurn: int = 1) -> int:
        playerTilesToMatchOrExceed = SearchUtils.count(map.pathable_tiles, lambda t: t.player == general.player)
        map.turn = toTurn
        for tile in map.pathable_tiles:
            if tile.isGeneral:
                tile.army = 1 + toTurn // 2
            else:
                tile.army = 0
                tile.player = -1
                # tile.reset_wrong_undiscovered_fog_guess()

        map.update()

        EarlyExpandUtils.DEBUG_ASSERTS = True

        return playerTilesToMatchOrExceed

    def execute_with_random_maps(
            self,
            runCount: int,
            runEach: typing.Callable[[MapBase, Tile, Tile, str], None],
            mapSkipFilterer: typing.Callable[[MapBase, Tile, Tile], bool] | None = None
    ):
        projRoot = pathlib.Path(__file__).parent
        folderWithHistoricals = projRoot / f'../Tests/GameContinuationEntries/'
        files = os.listdir(folderWithHistoricals)
        # joined = '\n'.join(files)
        # logbook.info(f'files:\n{joined}')

        successRuns = 0
        mapsRun = set()
        while successRuns < runCount:
            file = random.choice(files)
            if 'TagXHz0X4-' in file or 'nyeEPub4n---7--1165' in file:
                continue
            try:
                map, general, enemyGeneral = self.load_map_and_generals(f'GameContinuationEntries/{file}')
            except Exception as ex:
                logbook.warning(f'failed to load map {file}: {ex}')
                continue

            if mapSkipFilterer and mapSkipFilterer(map, general, enemyGeneral):
                logbook.info(f'skipped {file} due to mapSkipFilterer True')
                continue

            mapsRun.add(file)

            # playerMap =

            successRuns += 1
            runEach(map, general, enemyGeneral, file)

        mapList = "\r\n    ".join(mapsRun)
        logbook.info(f'maps used: \r\n    {mapList}')

    def execute_with_shuffled_tiles_on_maps(
            self,
            runCount: int,
            frTileCountLimit: int,
            runEach: typing.Callable[[MapBase, Tile, Tile, str], None],
            mapSkipFilterer: typing.Callable[[MapBase, Tile, Tile], bool] | None = None,
            shuffleMax: int | None = None,
            numFrEnToSwap: int = 5
    ):
        def mapFilterer(map: MapBase, general: Tile, enemyGeneral: Tile) -> bool:
            if map.players[general.player].tileCount < frTileCountLimit:
                return True
            if enemyGeneral is None:
                return True
            if mapSkipFilterer is not None and mapSkipFilterer(map, general, enemyGeneral):
                return True

            return False

        def mapShuffler(map: MapBase, general: Tile, enemyGeneral: Tile, mapFileName: str):
            frTiles = map.players[general.player].tiles

            enTiles = map.players[enemyGeneral.player].tiles

            shuffleCount = len(frTiles) if shuffleMax is None else shuffleMax

            for i in range(shuffleCount):
                tile1, tile2 = random.choices(frTiles, k=2)

                tile1.army, tile2.army = tile2.army, tile1.army

            shuffleCount = len(enTiles) if shuffleMax is None else shuffleMax
            for i in range(shuffleCount):
                tile1, tile2 = random.choices(enTiles, k=2)

                tile1.army, tile2.army = tile2.army, tile1.army

            frEnSwapped = 0
            iterations = 0
            while frEnSwapped < numFrEnToSwap:
                iterations += 1
                if iterations > 1000:
                    logbook.error(f'uh, infinite looped swapping tiles lol')
                    break
                frTile = random.choice(frTiles)
                if frTile.isGeneral:
                    continue

                enTile = random.choice(enTiles)
                if enTile.isGeneral:
                    continue

                map.players[general.player].tiles.remove(frTile)
                map.players[enemyGeneral.player].tiles.remove(enTile)

                map.players[general.player].tiles.append(enTile)
                map.players[enemyGeneral.player].tiles.append(frTile)

                enTile.player = general.player
                frTile.player = enemyGeneral.player

                frTile.army, enTile.army = enTile.army, frTile.army

                frEnSwapped += 1

            runEach(map, general, enemyGeneral, mapFileName)

        self.execute_with_random_maps(runCount, mapShuffler, mapFilterer)


