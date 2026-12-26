from typing import Any

import logbook
import time
import traceback
import typing
from queue import Queue

import DebugHelper
from BotHost import BotHostBase
from BotModules.BotRendering import BotRendering
from Models import Move
from Path import Path
from PerformanceTimer import NS_CONVERTER
from SearchUtils import count, where
from Sim.TextMapLoader import TextMapLoader
from Sim.MoveResolver import MoveResolver
from Viewer import ViewerProcessHost
from base.bot_base import create_thread
from base.client.generals import ChatUpdate
from base.client.map import MapBase, Tile, TILE_EMPTY, TILE_OBSTACLE, Score, TILE_FOG, TILE_MOUNTAIN, TileDelta
from bot_ek0x45 import EklipZBot


_MoveAssertionTile = Tile | tuple[int, int]
_MoveAssertionSide = _MoveAssertionTile | typing.Iterable[_MoveAssertionTile] | None
_MoveAssertion = (
    _MoveAssertionTile
    | tuple[int, int, bool]
    | tuple[_MoveAssertionSide, _MoveAssertionSide]
    | tuple[_MoveAssertionSide, _MoveAssertionSide, bool]
    | None)
_ExpectedMoveSide = Tile | typing.Iterable[Tile] | None
_ExpectedMove = tuple[Tile, bool | None] | tuple[_ExpectedMoveSide, _ExpectedMoveSide, bool | None] | None


def generate_player_map(player_index: int, map_raw: MapBase) -> MapBase:
    playerMap = [
            [Tile(x, y, tile=TILE_FOG, army=0, player=-1, tileIndex=y * map_raw.cols + x) for x in range(map_raw.cols)]
            for y in range(map_raw.rows)
    ]

    scores = [Score(n, map_raw.players[n].score, map_raw.players[n].tileCount, map_raw.players[n].dead,
                    map_raw.players[n].has_kill) for n in range(0, len(map_raw.players))]

    friendlyPlayers = [player_index]

    teams = None
    if map_raw.teams is not None:
        teams = [i for i in map_raw.teams]
        for p, t in enumerate(teams):
            if p != player_index and teams[player_index] == t:
                friendlyPlayers.append(p)

    map = MapBase(
        player_index=player_index,
        teams=teams,
        user_names=map_raw.usernames,
        turn=map_raw.turn,
        map_grid_y_x=playerMap,
        replay_url='42069',
        modifiers=[i for i, m in enumerate(map_raw.modifiers_by_id) if m])
    # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_simulator_player_map_retains_resume_markers - preserve txtmap resume markers while keeping live-start maps unmarked.
    map.resume_data = map_raw.resume_data.copy()
    map.resume_data_is_txtmap = map_raw.resume_data_is_txtmap

    map.is_custom_map = map_raw.is_custom_map
    map.swamps = {map.tiles_by_index[t.tile_index] for t in map_raw.tiles_by_index if t.isSwamp}
    for t in map.swamps:
        t.isSwamp = True

    # map.USE_OLD_MOVEMENT_DETECTION = False
    map.update_scores(scores)
    map.update_turn(map_raw.turn)
    for idx, realTile in enumerate(map_raw.tiles_by_index):
        hasVision = realTile.player in friendlyPlayers or any(
            filter(lambda t: t.player in friendlyPlayers, realTile.adjacents))

        tile = map.tiles_by_index[idx]
        if hasVision:
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_small_gather_adj_to_fog_should_not_double_gather_from_fog -
            # when the sim's ground-truth map was built from a bot-vision txtmap, belief-state fog general pins can be
            # present as tile=TILE_FOG + isGeneral + a claimed player. Copying isGeneral onto a fog-typed tile creates a
            # revealed-fog 'general' whose owner is -1, which registers at generals[-1] (slot 15) and crashes
            # update_reachable's players[genIdx] write. A fog-typed tile cannot be a real general, so drop the flag.
            map.update_visible_tile(realTile.x, realTile.y, realTile.tile, realTile.army, realTile.isCity,
                                    realTile.isGeneral and realTile.tile >= 0, is_desert=realTile.isDesert)
            if realTile.isMountain:
                tile.tile = TILE_MOUNTAIN
                tile.isMountain = True
        elif map.is_custom_map:
            tileToSend = realTile.tile
            if realTile.tile >= TILE_EMPTY:
                tileToSend = TILE_FOG
                if realTile.isCity or realTile.isMountain:
                    tileToSend = TILE_OBSTACLE

            map.update_visible_tile(realTile.x, realTile.y, tileToSend, realTile.army if realTile.tile < 0 else 0, realTile.isCity, is_general=False, is_desert=realTile.isDesert)
            if realTile.isMountain:
                tile.tile = TILE_MOUNTAIN
                tile.isMountain = True
            # tile.discovered = realTile.discovered
        else:
            if realTile.isCity or realTile.isMountain:
                tile = map.tiles_by_index[idx]
                tile.isMountain = False
                tile.tile = TILE_OBSTACLE
                tile.army = 0
                tile.isCity = False
                tile.discovered = realTile.discovered
                map.update_visible_tile(realTile.x, realTile.y, TILE_OBSTACLE, tile_army=0, is_city=False, is_general=False)
            else:
                map.update_visible_tile(realTile.x, realTile.y, TILE_FOG, tile_army=0, is_city=False, is_general=False)

    map.update(bypassDeltas=True)
    map.modifiers_by_id = map_raw.modifiers_by_id.copy()

    for i, player in enumerate(map_raw.players):
        map.players[i].cityCount = player.cityCount
        map.players[i].lastCityCount = player.cityCount

    return map


class GamePlayer(object):
    def __init__(self, map_raw: MapBase, player_index: int):
        self.index = player_index
        self.map: MapBase | None = generate_player_map(player_index, map_raw)
        self.move_history: typing.List[typing.Union[None, Move]] = []
        self.tiles_gained_this_turn: typing.Set[Tile] = set()
        self.tiles_lost_this_turn: typing.Set[Tile] = set()
        self.dead: bool = map_raw.players[player_index].dead
        self.captured_by: int = -1

    def set_captured(self, captured_by_player: int):
        self.dead = True
        self.captured_by = captured_by_player

    def __str__(self):
        return f'{self.index} {"alive" if not self.dead else "dead"}'

    def __repr__(self):
        return str(self)

    def set_map_vision(self, rawMap: MapBase):
        for tile in rawMap.get_all_tiles():
            playerTile = self.map.GetTile(tile.x, tile.y)
            playerTile.discovered = playerTile.visible
            if not playerTile.visible:
                playerTile.army = tile.army
                playerTile.visible = False
                playerTile.isCity = tile.isCity
                playerTile.isMountain = tile.discovered and tile.isMountain
                playerTile.isLookout = tile.discovered and tile.isLookout
                playerTile.isObservatory = tile.discovered and tile.isObservatory
                playerTile.player = tile.player
                playerTile.discovered = tile.discovered
                if playerTile.isGeneral != tile.isGeneral:
                    playerTile.isGeneral = tile.isGeneral
                # playerTile.tile = tile.tile
            if playerTile.isGeneral:
                self.map.players[playerTile.player].general = playerTile
                self.map.generals[playerTile.player] = playerTile

        for rawPlayer in rawMap.players:
            player = self.map.players[rawPlayer.index]

            if rawPlayer.aggression_factor > 0:
                player.aggression_factor = rawPlayer.aggression_factor

            if rawPlayer.delta25score > 0:
                player.delta25score = rawPlayer.delta25score

            if rawPlayer.delta25tiles > 0:
                player.delta25tiles = rawPlayer.delta25tiles

            if rawPlayer.knowsKingLocation > 0:
                player.knowsKingLocation = rawPlayer.knowsKingLocation

            if rawPlayer.last_seen_move_turn > 0:
                player.last_seen_move_turn = rawPlayer.last_seen_move_turn

            # Tests/test_Expansion.py::ExpansionTests.test_should_not_waste_expansion_move_into_enemy_imminent_capture:
            # playerMapVision is copied tile-by-tile into the bot map; rebind the exact inferred move
            # to the vision map's tiles or continuation tests lose the enemy movement direction.
            if rawPlayer.last_move is not None:
                rawSource, rawDest, rawMoveHalf = rawPlayer.last_move
                source = self.map.GetTile(rawSource.x, rawSource.y) if rawSource is not None else None
                dest = self.map.GetTile(rawDest.x, rawDest.y) if rawDest is not None else None
                player.last_move = (source, dest, rawMoveHalf)

            # BotGeneralSafety: propagate the fresh-reveal timestamp alongside
            # knowsKingLocation so resumed fogged maps keep episode triggers.
            if rawPlayer.king_location_revealed_turn >= 0:
                player.king_location_revealed_turn = rawPlayer.king_location_revealed_turn

            if rawPlayer.cityGainedTurn > 0:
                player.cityGainedTurn = rawPlayer.cityGainedTurn

            if rawPlayer.cityLostTurn > 0:
                player.cityLostTurn = rawPlayer.cityLostTurn

            player.leftGame = rawPlayer.leftGame
            if rawPlayer.leftGameTurn > 0:
                player.leftGameTurn = rawPlayer.leftGameTurn

            player.dead = rawPlayer.dead


class GameSimulator(object):
    def __init__(self, map_raw: MapBase, ignore_illegal_moves: bool = False, exclusive_player_map: int | None = None):
        """

        @param map_raw: Should be the full map
        @param exclusive_player_map: if passed, will not make a map for any other player (for testing simple map update stuff).
        """
        for tile in map_raw.get_all_tiles():
            if tile.tile == TILE_FOG:
                tile.tile = TILE_EMPTY
            if tile.isCity:
                tile.tile = tile.player
            if tile.tile == TILE_OBSTACLE or tile.isMountain:
                tile.tile = TILE_MOUNTAIN

        # force the map to internalize the above changes
        map_raw.init_grid_movable()
        map_raw.update(bypassDeltas=True)

        self.teams: typing.List[int] = map_raw.teams
        if self.teams is None:
            self.teams = [i for i in range(len(map_raw.players))]

        self.players: typing.List[GamePlayer] = [GamePlayer(map_raw, i) for i in range(len(map_raw.players))]
        if exclusive_player_map is not None:
            for player in self.players:
                if player.index != exclusive_player_map:
                    player.map = None
        self.turn: int = map_raw.turn
        self.sim_map: MapBase = map_raw
        self.moves: typing.List[typing.Union[None, Move]] = [None for i in range(len(map_raw.players))]
        self.moves_history: typing.List[typing.List[typing.Union[None, Move]]] = []
        """moves_history[-1] is the most recent set of moves, and moves_history[-1][0] would be player 0's selected move."""
        self.tiles_updated_this_cycle: typing.Set[Tile] = set()
        self.ignore_illegal_moves = ignore_illegal_moves

        # Initialize move resolver with the map
        self.move_resolver = MoveResolver(map_raw)

    def set_next_move(self, player_index: int, move: Move | None, force: bool = False) -> bool:
        if self.moves[player_index] is not None:
            if not force:
                raise AssertionError(f'player {player_index} already has a move queued this turn, {str(self.moves[player_index])}')
        self.moves[player_index] = move
        return True

    def execute_turn(self, dont_require_all_players_to_move=False):
        # Create initial move list with player indices
        move_list = [pair for pair in enumerate(self.moves)]

        logbook.info(f'SIM MAP TURN {self.turn + 1}')
        self.sim_map.update_turn(self.turn + 1)
        for tile in self.sim_map.get_all_tiles():
            tile.delta.oldArmy = tile.army
            tile.delta.oldOwner = tile.player
            tile.delta.newOwner = tile.player

        # Determine move order using the resolver instead of simple turn-based alternating priority
        valid_moves = []
        for player, move in move_list:
            p = self.players[player]
            p.move_history.append(move)
            if move is not None:
                valid_moves.append((player, move))
            elif not dont_require_all_players_to_move:
                raise AssertionError(f'player {player} does not have a move queued yet for turn {self.turn}')

        # Use the move resolver to determine the order of moves
        move_order = self.move_resolver.determine_move_order(valid_moves)

        # Execute moves in the determined order, consuming both moves of a
        # mutual general capture (general trade) atomically when found.
        # Tests: Tests/test_GeneralTrade.py test_sim__general_trade__world_state
        consumed_move_indices: typing.Set[int] = set()
        for moveIndex, (player, move) in enumerate(move_order):
            if moveIndex in consumed_move_indices:
                continue
            tradePartnerIndex = self._get_mutual_general_trade_partner(move_order, moveIndex, consumed_move_indices)
            if tradePartnerIndex != -1:
                partnerPlayer, partnerMove = move_order[tradePartnerIndex]
                logbook.info(f'SIM executing general trade: p{player} {move.source.x},{move.source.y}->{move.dest.x},{move.dest.y} and p{partnerPlayer} {partnerMove.source.x},{partnerMove.source.y}->{partnerMove.dest.x},{partnerMove.dest.y}')
                self._execute_general_trade(player, move, partnerPlayer, partnerMove)
                # Tests: Tests/test_FfaGeneralTrade.py - mirror the server's
                # general_trade system message to every player's map before
                # the update that applies the swap (server event turn T,
                # effect T+1), same ingestion path as the live client. In
                # SilentWar the payload is anonymous (no pair) exactly like
                # the real server - the sim never leaks the pair through a
                # hidden channel.
                if self.sim_map.has_silent_war:
                    tradePayload = {
                        'text': 'Two players traded generals.',
                        'turn': self.turn,
                        'eventType': 'general_trade',
                    }
                else:
                    tradePayload = {
                        'text': f'{self.sim_map.usernames[player]} and {self.sim_map.usernames[partnerPlayer]} traded generals.',
                        'multiText': [self.sim_map.usernames[player], ' and ', self.sim_map.usernames[partnerPlayer], ' traded generals.'],
                        'multiColors': [player, None, partnerPlayer, None],
                        'turn': self.turn,
                        'eventType': 'general_trade',
                    }
                for p in self.players:
                    if p.map is not None:
                        p.map.handle_general_trade_message(tradePayload)
                consumed_move_indices.add(tradePartnerIndex)
                continue
            self._execute_move(player, move)

        self.turn = self.turn + 1
        self.moves_history.append(self.moves)
        self.moves = [None for _ in self.moves]
        # intentionally do this before increments so we dont need to deal with expected deltas
        self._update_tile_deltas()
        self._update_map_values_for_any_increments()
        self._update_scores()
        logbook.info(f'END SIM MAP TURN {self.turn}, UPDATING PLAYER MAPS')

        self.send_update_to_player_maps()
        self.tiles_updated_this_cycle = set()

    def is_game_over(self) -> bool:
        livingTeams = set()
        for player in self.players:
            if player.map is not None and player.map.complete:
                player.dead = True
            if not player.dead:
                livingTeams.add(self.teams[player.index])
                logbook.info(f'player {player.index} still alive')

        if len(livingTeams) > 1:
            logbook.info(f'living teams {livingTeams}')
            return False

        logbook.info(f'Detected game win')

        for player in self.players:
            if not player.dead and player.map is not None:
                player.map.complete = True
                player.map.result = True

        return True

    def _execute_move(self, player_index: int, move: Move):
        player = self.players[player_index]
        sourceTile = self.sim_map.GetTile(move.source.x, move.source.y)
        destTile = self.sim_map.GetTile(move.dest.x, move.dest.y)
        if sourceTile.player != player_index:
            if not self.ignore_illegal_moves and sourceTile not in self.tiles_updated_this_cycle and self.sim_map.is_player_on_team_with(player_index, self.sim_map.player_index):
                raise AssertionError(f'player {player_index} made a move from a tile they dont own. {str(move)}')
            return

        if sourceTile.army <= 1:
            # this happens when the tile they are moving gets attacked and is not necessarily a problem
            if not self.ignore_illegal_moves and sourceTile not in self.tiles_updated_this_cycle and self.sim_map.is_player_on_team_with(player_index, self.sim_map.player_index):
                raise AssertionError(f'player {player_index} made a move from a {sourceTile.army} army tile. {str(move)}')
            return

        if destTile.isMountain:
            if not self.ignore_illegal_moves:
                raise AssertionError(f'player {player_index} made a move into a mountain. {str(move)}')
            return

        armyBeingMoved = sourceTile.army - 1
        if move.move_half:
            armyBeingMoved = sourceTile.army // 2

        sourceTile.army = sourceTile.army - armyBeingMoved

        isAlliedGeneralDest = (destTile.isGeneral and self.teams[destTile.player] == self.teams[player_index])

        if not destTile.isNeutral and self.teams[destTile.player] == self.teams[player_index]:
            destTile.army += armyBeingMoved
            # destTile.delta.armyDelta += armyBeingMoved
            if not destTile.isGeneral and destTile.player != player_index:
                # captured teammates tile
                destPlayer = self.players[destTile.player]
                destTile.player = player_index
                self._stage_tile_captured_events(destTile, player, destPlayer)

        else:
            destTile.army -= armyBeingMoved

            destPlayer = None
            if destTile.player >= 0:
                destPlayer = self.players[destTile.player]
            # destTile.delta.armyDelta -= armyBeingMoved

            if destTile.army < 0:
                destTile.army = 0 - destTile.army
                self._stage_tile_captured_events(destTile, player, destPlayer)
                if destTile.isGeneral:
                    genArmy = destTile.army
                    # player killed
                    destTile.isGeneral = False
                    self._execute_player_capture(player, destPlayer)
                    # we just incorrectly halved this, set it back to what it should be
                    destTile.army = genArmy
                    destTile.isCity = True

                destTile.player = player_index
                # destTile.delta.newOwner = player_index

        sourceTile.delta.toTile = destTile
        destTile.delta.fromTile = sourceTile

        self.tiles_updated_this_cycle.add(sourceTile)
        self.tiles_updated_this_cycle.add(destTile)

    def _stage_tile_captured_events(self, captured_tile: Tile, capturing_player: GamePlayer, captured_player: GamePlayer | None):
        if captured_player is not None:
            captured_player.tiles_lost_this_turn.add(captured_tile)
            if captured_tile in captured_player.tiles_gained_this_turn:
                captured_player.tiles_gained_this_turn.remove(captured_tile)
        captured_tile.turn_captured = self.turn
        capturing_player.tiles_gained_this_turn.add(captured_tile)

    def _execute_player_capture(self, capturer: GamePlayer, captured: GamePlayer):
        for row in self.sim_map.grid:
            for mapTile in row:
                if mapTile.player == captured.index:
                    mapTile.player = capturer.index
                    mapTile.army -= mapTile.army // 2
                    self.tiles_updated_this_cycle.add(mapTile)
                    self._stage_tile_captured_events(mapTile, capturer, captured)

        captured.set_captured(capturer.index)
        for player in self.players:
            player.map.handle_player_capture(capturer.index, captured.index)

    def _update_map_values_for_any_increments(self):
        if self.sim_map.turn != self.turn:
            raise AssertionError(f'Something desynced, sim_map.turn + 1 was {self.sim_map.turn} while sim turn was {self.turn}')

        isCityBonus = self.turn & 1 == 0
        isArmyBonus = self.turn % 50 == 0
        for mapTile in self.sim_map.tiles_by_index:
            updated = False
            if isCityBonus:
                if mapTile.isGeneral or (mapTile.isCity and not mapTile.isNeutral):
                    mapTile.army += 1
                    updated = True
                if mapTile.isSwamp and mapTile.player >= 0:
                    mapTile.army -= 1
                    if mapTile.army == 0:
                        mapTile.player = -1
                    updated = True

            if isArmyBonus and mapTile.player >= 0 and not mapTile.isDesert:
                mapTile.army += 1
                updated = True

            if updated:
                self.tiles_updated_this_cycle.add(mapTile)

    def _update_scores(self):
        # carry the authoritative credited-kill flag through the simulated scoreboard so a
        # resumed game does not wipe a known has_kill back to unknown each cycle.
        scores = [Score(player.index, 0, 0, player.dead, self.sim_map.players[player.index].has_kill)
                  for player in self.players]

        for row in self.sim_map.grid:
            for mapTile in row:
                if mapTile.isNeutral or mapTile.isMountain:
                    continue

                tilePlayerScore = scores[mapTile.player]

                tilePlayerScore.tiles += 1
                tilePlayerScore.total += mapTile.army

        self.sim_map.update_scores(scores)

    def _send_updates_to_player_maps(self, noDeltas=False):
        # actual server client map executes in this order:
        # turn
        # scores
        # tile data
        # call update

        for player in self.players:
            if player.map is None:
                continue

            logbook.info(f'----')
            logbook.info(f'----')
            logbook.info(f'SIM SENDING TURN {self.turn} MAP UPDATES TO PLAYER {player.index}')
            player.map.update_turn(self.turn)

            playerScoreClone = [Score(score.player, score.total, score.tiles, score.dead, score.has_kill)
                                for score in self.sim_map.scores]
            player.map.update_scores(playerScoreClone)

            # send updates for tiles they lost vision of
            # send updates for tiles they can see
            for tile in self.sim_map.get_all_tiles():
                # the way the game client works, it always 'updates' every tile on the players map even if it didn't get a server update, that's why the deltas were ghosting in the sim
                # if tile in self.tiles_updated_this_cycle:
                playerHasVision = (not tile.isNeutral and self.teams[tile.player] == self.teams[player.index]) or any(filter(lambda adj: not adj.isNeutral and self.teams[adj.player] == self.teams[player.index], tile.adjacents))
                if playerHasVision:
                    # Owned tiles must send the player index (the server diff value), not tile.tile:
                    # Tile.player.setter only syncs .tile when tile.visible, which is never true on the
                    # sim map, so post-load captures leave .tile stale (TILE_EMPTY/old owner) and the
                    # vision map would mark owned tiles neutral - silently disabling emergences.
                    player.map.update_visible_tile(tile.x, tile.y, tile.player if tile.player >= 0 else tile.tile, tile.army, tile.isCity, tile.isGeneral)
                else:
                    self._send_player_lost_vision_of_tile(player, tile)

            player.map.update(bypassDeltas=noDeltas)
            player.tiles_lost_this_turn = set()
            player.tiles_gained_this_turn = set()
            if noDeltas:
                for tile in player.map.get_all_tiles():
                    tile.turn_captured = 0
        logbook.info(f'END SIM PLAYER MAP UPDATES FOR TURN {self.turn}')

    def _send_player_lost_vision_of_tile(self, player: GamePlayer, tile: Tile):
        tileVal = TILE_FOG
        if (tile.isMountain or tile.isCity) and not tile.isGeneral:
            tileVal = TILE_OBSTACLE
        # pretend we're the game server
        player.map.update_visible_tile(tile.x, tile.y, tileVal, tile_army=0, is_city=False, is_general=False)

    def end_game(self):
        for player in self.players:
            if player.map is None:
                continue
            player.map.result = False
            player.map.complete = True

    def set_general_vision(self, playerToReveal, playerToRevealTo, hidden=False):
        revealGeneral = self.sim_map.generals[playerToReveal]

        player = self.players[playerToRevealTo]
        if not hidden:
            player.map.update_visible_tile(revealGeneral.x, revealGeneral.y, revealGeneral.player, revealGeneral.army, is_city=False, is_general=True)
            player.map.update_visible_tile(revealGeneral.x, revealGeneral.y, TILE_FOG, 0, is_city=False, is_general=False)
        else:
            # we're hiding the general
            self.set_tile_vision(playerToRevealTo, revealGeneral.x, revealGeneral.y, undiscovered=True, hidden=True)
            player.map.generals[playerToReveal] = None

    def set_tile_vision(self, playerToRevealTo, x, y, hidden=False, undiscovered=False):
        player = self.players[playerToRevealTo]
        tile = self.sim_map.GetTile(x, y)
        if not undiscovered:
            player.map.update_visible_tile(tile.x, tile.y, tile.player, tile.army, is_city=tile.isCity, is_general=tile.isGeneral)
            if hidden:
                player.map.update_visible_tile(tile.x, tile.y, TILE_OBSTACLE if tile.isCity or tile.isMountain else TILE_FOG, 0, is_city=False, is_general=False)
        else:
            # we're hiding the general
            playerTile = player.map.GetTile(tile.x, tile.y)
            playerTile.visible = False
            playerTile.discovered = False
            playerTile.tile = TILE_OBSTACLE if tile.isCity or tile.isMountain else TILE_FOG
            playerTile.isCity = False
            playerTile.isGeneral = False
            playerTile.army = 0
            playerTile.player = -1

    def send_update_to_player_maps(self, noDeltas=False):
        self._send_updates_to_player_maps(noDeltas)

    def reset_player_map_deltas(self):
        for player in self.players:
            if player.map is not None:
                player.map.clear_deltas_and_score_history()

    def _update_tile_deltas(self):
        for tile in self.tiles_updated_this_cycle:
            if tile.player != tile.delta.oldOwner:
                tile.delta.armyDelta = 0 - tile.army - tile.delta.oldArmy
                tile.delta.newOwner = tile.player

            elif tile.army != tile.delta.oldArmy:
                tile.delta.armyDelta = tile.army - tile.delta.oldArmy

    def _get_mutual_general_trade_partner(self, move_order: typing.List[typing.Tuple[int, Move]], moveIndex: int, consumed_move_indices: typing.Set[int]) -> int:
        """
        Checks whether the move at moveIndex targets an enemy general AND some
        later (not yet executed) move of that enemy would likewise capture this
        player's general. Mirrors Game.js getMutualGeneralSwapMoveIndex /
        checkAttackValid / wouldAttackCaptureGeneral.
        Tests: Tests/test_GeneralTrade.py test_sim__general_trade__world_state,
        test_sim__general_trade__negative_control_tie_fails,
        test_sim__general_trade__negative_control_allied.

        @param move_order: prioritized (playerIndex, move) list.
        @param moveIndex: index in move_order of the candidate move.
        @param consumed_move_indices: indices already consumed by a trade.
        @return: index of the partner move in move_order, or -1.
        """
        player_index, move = move_order[moveIndex]
        player = self.players[player_index]
        if player.dead:
            return -1
        destTile = self.sim_map.GetTile(move.dest.x, move.dest.y)
        if not destTile.isGeneral or destTile.isMountain:
            return -1
        opponentIndex = destTile.player
        if opponentIndex < 0 or opponentIndex == player_index:
            return -1
        if self.teams[opponentIndex] == self.teams[player_index]:
            return -1
        if self.sim_map.generals[opponentIndex] is not destTile:
            return -1
        playerGen = self.sim_map.generals[player_index]
        for otherIndex in range(moveIndex + 1, len(move_order)):
            if otherIndex in consumed_move_indices:
                continue
            oPlayer, oMove = move_order[otherIndex]
            if oPlayer != opponentIndex:
                continue
            if oMove.dest.x != playerGen.x or oMove.dest.y != playerGen.y:
                continue
            if not self._would_move_capture_general(player_index, move, oMove):
                continue
            if not self._would_move_capture_general(opponentIndex, oMove, move):
                continue
            return otherIndex
        return -1

    def _would_move_capture_general(self, player_index: int, move: Move, defender_move: Move) -> bool:
        """
        Mirrors Game.js wouldAttackCaptureGeneral/checkAttackValid: the source
        must still be owned by the attacker, have an army > 1, not be a
        mountain, and be orthogonally adjacent to the target; the sent army
        must exceed the defense left on the target general (which is the
        defender's own move reserve only when the defender's opposing move
        starts ON that general).
        """
        srcTile = self.sim_map.GetTile(move.source.x, move.source.y)
        destTile = self.sim_map.GetTile(move.dest.x, move.dest.y)
        if srcTile.player != player_index:
            return False
        if srcTile.army <= 1:
            return False
        if srcTile.isMountain:
            return False
        # orthogonally adjacent via the map's movable links (respects torus /
        # map modifiers instead of hard-coded Manhattan distance)
        if destTile not in srcTile.movable:
            return False
        sentArmy = srcTile.army // 2 if move.move_half else srcTile.army - 1
        defSrc = self.sim_map.GetTile(defender_move.source.x, defender_move.source.y)
        if defSrc is destTile:
            defenseArmy = (destTile.army + 1) // 2 if defender_move.move_half else 1
        else:
            defenseArmy = destTile.army
        return sentArmy > defenseArmy

    def _execute_general_trade(self, playerA: int, moveA: Move, playerB: int, moveB: Move) -> None:
        """
        Atomic mutual general capture (general trade), mirroring Game.js
        executeMutualGeneralSwap (lines ~4167-4325): all non-general owned
        tiles swap to the other player at ceil(army/2), attack source tiles
        keep only ceil(reserve/2) where reserve is 1 for a full move or
        ceil(army/2) for a half move, and each captured general transfers to
        the attacker with its full unhalved leftover (sentArmy - defense),
        remaining isGeneral (never a city, nobody dies, no capture stats).
        Bonuses/increments for the new turn are applied afterwards by the
        normal increment pass.
        Tests: Tests/test_GeneralTrade.py test_sim__general_trade__world_state.
        """
        simMap = self.sim_map
        genA = simMap.generals[playerA]
        genB = simMap.generals[playerB]
        srcA = simMap.GetTile(moveA.source.x, moveA.source.y)
        srcB = simMap.GetTile(moveB.source.x, moveB.source.y)

        reserveA = (srcA.army + 1) // 2 if moveA.move_half else 1
        reserveB = (srcB.army + 1) // 2 if moveB.move_half else 1
        sentA = srcA.army - reserveA
        sentB = srcB.army - reserveB
        defenseAtGenB = reserveB if srcB is genB else genB.army
        defenseAtGenA = reserveA if srcA is genA else genA.army
        capturedGenArmyB = max(0, sentA - defenseAtGenB)
        capturedGenArmyA = max(0, sentB - defenseAtGenA)

        playerObjA = self.players[playerA]
        playerObjB = self.players[playerB]

        # one pass over ORIGINAL ownership of both players: swap every
        # non-general tile at ceil(army/2), with attack-source reserves used
        # in place of the source's full army before halving.
        for tile in simMap.get_all_tiles():
            if tile.player != playerA and tile.player != playerB:
                continue
            if tile is genA or tile is genB:
                continue
            sourceArmy = tile.army
            if tile is srcA:
                sourceArmy = reserveA
            elif tile is srcB:
                sourceArmy = reserveB
            tile.army = (sourceArmy + 1) // 2
            if tile.player == playerA:
                tile.player = playerB
                self._stage_tile_captured_events(tile, playerObjB, playerObjA)
            else:
                tile.player = playerA
                self._stage_tile_captured_events(tile, playerObjA, playerObjB)
            self.tiles_updated_this_cycle.add(tile)

        # captured generals keep isGeneral and get the unhalved leftovers
        # (Tile.player setter asserts on general owner changes, so toggle the
        # flag around it - the general identity itself is preserved by the trade)
        genA.isGeneral = False
        genA.player = playerB
        genA.isGeneral = True
        genA.army = capturedGenArmyA
        self._stage_tile_captured_events(genA, playerObjB, playerObjA)
        genB.isGeneral = False
        genB.player = playerA
        genB.isGeneral = True
        genB.army = capturedGenArmyB
        self._stage_tile_captured_events(genB, playerObjA, playerObjB)
        self.tiles_updated_this_cycle.add(genA)
        self.tiles_updated_this_cycle.add(genB)

        # move deltas point attacker -> captured general (same convention as _execute_move)
        srcA.delta.toTile = genB
        genB.delta.fromTile = srcA
        srcB.delta.toTile = genA
        genA.delta.fromTile = srcB

        # the generals array entries are swapped between the two players
        simMap.generals[playerA] = genB
        simMap.generals[playerB] = genA
        simMap.players[playerA].general = genB
        simMap.players[playerB].general = genA


class GameSimulatorHost(object):
    def __init__(
            self,
            map: MapBase,
            player_with_viewer: int = -1,
            playerMapVision: MapBase | None = None,
            afkPlayers: None | typing.List[int] = None,
            allAfkExceptMapPlayer: bool = False,
            teammateNotAfk: bool = False,
            respectTurnTimeLimitToDropMoves: bool = False,
            disableOtherPlayerMaps: bool = False,
            botInitOnly: bool = False):
        """

        @param map:
        @param player_with_viewer:
        @param playerMapVision:
        @param afkPlayers:
        @param allAfkExceptMapPlayer:
        @param respectTurnTimeLimitToDropMoves: Note that if capturing logging in pycharm unit tests, the logging makes the program REALLY slow so moves will drop like flies...
        @param botInitOnly: Set to true if you don't need to call the make-move method in the bot, and will be queueing all its own moves. Calls missed-move func only.
        """
        self.queued_tile_pings: "Queue[typing.Tuple[int, Tile]]" = Queue()
        self.queued_chat_messages: "Queue[typing.Tuple[int, str, bool]]" = Queue()
        self.move_queue: typing.List[typing.List[Move | None]] = [[] for player in map.players]
        playerWithMap = None
        if disableOtherPlayerMaps:
            playerWithMap = player_with_viewer
        self.sim: GameSimulator = GameSimulator(map, ignore_illegal_moves=False, exclusive_player_map=playerWithMap)
        self.init_only: bool = botInitOnly
        self.do_not_notify_bot_on_move_overrides: bool = False
        """If set to True, the bot will not be notified when its move is updated by queue_player_moves allowing the simulation of laggy moves / dropped moves from the bots perspective."""

        self.simulated_excess_move_time_wasted_by_player: typing.List[float] = [0.0 for player in map.players]
        self.update_receive_lag: float = 0.005
        self.turn_real_time_simulated_update_interval: float = 0.5
        """No matter what rate the sim is running at, we use this as the 'pretend' time between updates (so no matter the sim rate, if a player spends 2 seconds on a move, it drops 4 turns)"""
        self.force_lag_turn_even_with_debugger: bool = False
        """Set to true to force 'lag turns' for long running calculations even when the debugger is attached. Only set to True when debugging lag-move-handling code."""

        self.bot_hosts: typing.List[BotHostBase | None] = [None for player in self.sim.players]
        self.dropped_move_counts_by_player: typing.List[int] = [0 for player in self.sim.players]

        self.player_move_cutoff_time: float = 0.35
        """If a player takes longer to move than this, and a debugger is not attached, then the players move will be discarded and an error logged. Does not include the first 12 turns."""

        self._between_turns_funcs: typing.List[typing.Callable] = []

        self._expected_moves_list: list[_ExpectedMove] | None = None
        self._expected_moves_index: int = 0
        self._expected_moves_player: int = -1
        self._expected_moves_prev_dest: Tile | None = None
        self._expected_moves_last_asserted_turn: int = -1

        self._no_low_value_gather_min_value: int = 1
        self._no_low_value_gather_player: int = -1

        self.forced_afk_players: typing.List[int] = []
        if afkPlayers is not None:
            self.forced_afk_players = afkPlayers

        if allAfkExceptMapPlayer:
            self.forced_afk_players = [i for i in where(range(len(map.players)), lambda p: p != map.player_index)]

        if teammateNotAfk:
            for teammate in map.teammates:
                self.forced_afk_players.remove(teammate)

        self.player_with_viewer: int = player_with_viewer

        self.respect_turn_time_limit: bool = respectTurnTimeLimitToDropMoves
        self.paused: bool = False
        self.frame_skips_queued: int = 0

        charMap = [c for c, idx in TextMapLoader.get_player_char_index_map()]

        for i in range(len(self.bot_hosts)):
            char = charMap[i]
            if i in self.forced_afk_players:
                # just leave the botHost as None for the afk player
                continue
            if self.sim.sim_map.players[i].dead:
                continue
            # i=i captures the current value of i in the lambda, otherwise all players lambdas would send the last players player index...
            hasUi = i == player_with_viewer or player_with_viewer == -2
            botMover = lambda source, dest, moveHalf, i=i: self.sim.set_next_move(player_index=i, move=Move(source, dest, moveHalf))
            botPinger = lambda tile, i=i: self.enqueue_teammates_tile_ping(player=i, tile=tile)
            botChatter = lambda message, teamChat, i=i: self.enqueue_chat_message(player=i, message=message, teamChat=teamChat)
            botHost = BotHostBase(char, botMover, botPinger, botChatter, 'test', noUi=not hasUi, alignBottom=True, throw=True, useTestViewerPositions=True)

            # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
            # force background WRP work to complete inline so simulator moves are deterministic.
            botHost.eklipz_bot.run_background_work_synchronously = True
            self.bot_hosts[i] = botHost

        self.sim._update_scores()
        self.sim.send_update_to_player_maps(noDeltas=True)

        if playerMapVision is not None:
            self.apply_map_vision(playerMapVision.player_index, rawMap=playerMapVision)
        # # clear all the tile deltas and stuff.
        # for player in self.sim.players:
        #     player.map.update_turn(self.sim.sim_map.turn)
        #
        #     player.map.update()

        for playerIndex, botHost in enumerate(self.bot_hosts):
            if botHost is None:
                continue
            player = self.sim.players[playerIndex]
            # this actually just initializes the bots viewers and stuff, we throw this first move away
            botHost.eklipz_bot.initialize_from_map_for_first_time(player.map)
            # botHost.eklipz_bot.player = (botHost.eklipz_bot.general.player + 1) % 2
            # botHost.eklipz_bot.targetPlayerObj = botHost.eklipz_bot._map.players[botHost.eklipz_bot.player]
            botHost.eklipz_bot.is_pre_resume_init_turn = playerMapVision is not None and playerIndex == playerMapVision.player_index
            botHost.receive_update_no_move(player.map, time.time_ns() / NS_CONVERTER)

            # botHost.eklipz_bot.init_turn()
            # botHost.make_move(player.map, time.time_ns() / NS_CONVERTER)

            botHost.eklipz_bot.city_expand_plan = None
            botHost.eklipz_bot.timings = None
            botHost.eklipz_bot.curPath = None
            botHost.eklipz_bot.cached_scrims.clear()
            botHost.eklipz_bot._expansion_value_matrix = None
            botHost.eklipz_bot.targetingArmy = None
            botHost.eklipz_bot.armyTracker.lastTurn = map.turn
            botHost.eklipz_bot.undiscovered_priorities = None
            botHost.eklipz_bot._evaluatedUndiscoveredCache = []
            botHost.last_init_turn = map.turn - 1
            if botHost.eklipz_bot.teammate_communicator is not None:
                botHost.eklipz_bot.teammate_communicator.begin_next_turn()
                botHost.eklipz_bot.teammate_communicator.begin_next_turn()
            botHost.eklipz_bot.viewInfo.clear_for_next_turn()
            if playerMapVision is not None and playerIndex == playerMapVision.player_index:
                botHost.eklipz_bot.load_resume_data(playerMapVision.resume_data)

        # throw the initialized moves away
        self.sim.moves = [None for move in self.sim.moves]
        self.sim.reset_player_map_deltas()
        self.give_players_perfect_initial_city_information()

    def run_sim(self, run_real_time: bool = True, turn_time: float = 0.5, turns: int = 10000) -> int | None:
        """
        Runs a sim for some number of turns and returns the player who won in that time (or None if no winner).

        @param run_real_time:
        @param turn_time:
        @param turns:
        @return:
        """
        if ViewerProcessHost.is_bypass_ui_enabled():
            run_real_time = False
        self.give_players_perfect_initial_city_information()
        self.dropped_move_counts_by_player = [0 for player in self.sim.players]

        if run_real_time:
            self.start_viewers()

        if run_real_time:
            stopSleep = time.perf_counter() + 0.5
            while time.perf_counter() < stopSleep:
                # time to look at the first move, pygame doesn't start up that quickly
                time.sleep(0.2)

        winner = None
        try:
            turnsRun = 0

            while turnsRun < turns:
                winner = self.execute_turn(run_real_time=run_real_time, turn_time=turn_time)
                if winner is not None:
                    break
                turnsRun += 1
            if not self.sim.is_game_over():
                for idx, botHost in enumerate(self.bot_hosts):
                    if botHost is not None and not self.sim.players[idx].dead:
                        # perform the final 'bot' turn without actual executing the move or getting the next
                        # server update. Allows things like the army tracker etc and the map viewer to update with the
                        # bots final calculated map state and everything.
                        if self.init_only:
                            botHost.receive_update_no_move(self.sim.players[idx].map, updateReceivedTime=time.time_ns() / NS_CONVERTER)
                        else:
                            botHost.make_move(self.sim.players[idx].map, time.time_ns() / NS_CONVERTER)

                # run these one last time
                for func in self._between_turns_funcs:
                    self._run_between_turns_func(run_real_time, func)
        except:
            try:
                self.sim.end_game()
                for botHost in self.bot_hosts:
                    if botHost is None:
                        continue
                    botHost.notify_game_over()
            except:
                logbook.error(f"(error v notifying bots of game over turn {self.sim.turn})")
                logbook.error(traceback.format_exc())
                logbook.error("(error ^ notifying bots of game over above, less important than real error logged below)")

            logbook.error(f"(error v running bot sim turn {self.sim.turn})")
            logbook.error(traceback.format_exc())
            logbook.critical(f'IMPORT TEST FILES FOR TURN {self.sim.turn} FROM @ {repr([b.eklipz_bot.logDirectory for b in self.bot_hosts if b is not None])}')
            raise

        if run_real_time:
            self.wait_until_viewer_closed_or_time_elapses(min(3.0, max(1.5, turn_time * 4)))

        self.sim.end_game()
        for botHost in self.bot_hosts:
            if botHost is None:
                continue
            botHost.notify_game_over()

        if winner == -1:
            winner = None
        return winner

    def start_viewers(self):
        """
        Initialize the viewer process for every bot host that has UI enabled and
        push the first frame. run_sim calls this automatically, but tests that
        drive execute_turn manually (e.g.
        Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend)
        must call it themselves or botHost._viewer stays None and every
        send_update_to_viewer site silently no-ops - debugMode then appears to
        do nothing.
        """
        if ViewerProcessHost.is_bypass_ui_enabled():
            return
        botHost: BotHostBase
        for botHost in self.bot_hosts:
            if botHost is None:
                continue

            if botHost.has_viewer:
                botHost.initialize_viewer(botHost.eklipz_bot.no_file_logging, onClick=self.on_click)
                botHost.run_viewer_loop()
                BotRendering.prep_view_info_for_render(botHost.eklipz_bot, None)
                botHost._viewer.send_update_to_viewer(botHost.eklipz_bot.viewInfo, botHost.eklipz_bot._map)

    def on_click(self, tile: Tile, isRightClick: bool):
        if isRightClick:
            if self.paused:
                self.paused = False
            else:
                self.paused = True
        else:
            self.skip_frame()

    def skip_frame(self):
        self.frame_skips_queued += 1

    def make_player_afk(self, player: int):
        self.forced_afk_players.append(player)

    def reveal_player_general(self, playerToReveal: int, playerToRevealTo: int, hidden=False):
        self.sim.set_general_vision(playerToReveal, playerToRevealTo, hidden=hidden)
        revealPlayer = self.sim.players[playerToRevealTo]
        revealGeneral = self.sim.sim_map.generals[playerToReveal]

        revealPlayer.map.players[playerToRevealTo].knowsKingLocation = True

        if hidden:
            botHost = self.bot_hosts[playerToRevealTo]
            playerTile = revealPlayer.map.GetTile(revealGeneral.x, revealGeneral.y)
            if botHost is not None and playerTile in botHost.eklipz_bot.armyTracker.armies:
                del botHost.eklipz_bot.armyTracker.armies[playerTile]

                revealPlayer.map.players[playerToRevealTo].knowsKingLocation = False

    # def reveal_player_tile(self, playerToTileTo, x, y):
    #     self.sim.set_general_vision(playerToReveal, playerToRevealTo, hidden=hidden)
    #     revealPlayer = self.sim.players[playerToRevealTo]
    #     revealGeneral = self.sim.sim_map.generals[playerToReveal]
    #
    #     if hidden:
    #         botHost = self.bot_hosts[playerToRevealTo]
    #         playerTile = revealPlayer.map.GetTile(revealGeneral.x, revealGeneral.y)
    #         if botHost is not None and playerTile in botHost.eklipz_bot.armyTracker.armies:
    #             del botHost.eklipz_bot.armyTracker.armies[playerTile]

    def apply_map_vision(self, player: int, rawMap: MapBase):
        playerToGiveVision = self.sim.players[player]
        playerToGiveVision.set_map_vision(rawMap)

    def queue_player_moves_str(self, player: int, moves_str: str):
        """
        x,y->x',y'->... to represent paths.
        double space to separate individual paths.
        double space 'none' double space to represent no-op moves.

        @param player:
        @param moves_str:
        @return:
        """
        pMap = self.sim.players[player].map
        if pMap is None:
            pMap = self.sim.sim_map
        paths = moves_str.split('  ')
        for path_str in paths:
            if path_str.strip().lower() == 'none':
                self.move_queue[player].append(None)
                continue

            moves = path_str.split('->')
            prevTile: Tile | None = None
            for move_str in moves:
                (nextTile, moveHalf) = self.get_player_tile_from_move_str(player, move_str)
                if prevTile is None:
                    prevTile = nextTile
                    continue

                if prevTile.x != nextTile.x and prevTile.y != nextTile.y:
                    raise AssertionError(f'Cannot jump diagonally between {str(prevTile)} and {str(nextTile)}')

                xInc = nextTile.x - prevTile.x
                if xInc < 0:
                    xInc = -1
                elif xInc > 0:
                    xInc = 1

                yInc = nextTile.y - prevTile.y
                if yInc < 0:
                    yInc = -1
                elif yInc > 0:
                    yInc = 1

                while prevTile.x != nextTile.x or prevTile.y != nextTile.y:
                    currentTile = pMap.GetTile(prevTile.x + xInc, prevTile.y + yInc)
                    self.move_queue[player].append(Move(prevTile, currentTile, moveHalf))
                    prevTile = currentTile

    def queue_player_move(self, player: int, move: Move | None):
        playerObj = self.sim.players[player]
        if move is None:
            self.move_queue[player].append(move)
            return

        self.move_queue[player].append(Move(playerObj.map.GetTile(move.source.x, move.source.y), playerObj.map.GetTile(move.dest.x, move.dest.y), move.move_half))

    def queue_player_leafmoves(self, player: int, num_moves: int = 100, allow_non_neutral: bool = False):
        used = set()
        curMove = 0
        for tile in self.sim.sim_map.get_all_tiles():
            if tile in used:
                continue
            if tile.player == player:
                for adj in tile.movable:
                    if adj in used:
                        continue

                    if not allow_non_neutral and not adj.isNeutral:
                        continue

                    if self.sim.sim_map.is_tile_on_team_with(adj, player):
                        continue

                    if adj.isMountain:
                        continue

                    if tile.army - 1 > adj.army:
                        used.add(tile)
                        used.add(adj)
                        self.queue_player_move(player, Move(tile, adj))
                        curMove += 1
                        break
            if curMove >= num_moves:
                break

        for tile in self.sim.sim_map.get_all_tiles():
            if tile in used:
                continue
            if tile.player == player:
                for adj in tile.movable:
                    if adj in used:
                        continue

                    if not allow_non_neutral and not adj.isNeutral:
                        continue

                    if self.sim.sim_map.is_tile_on_team_with(adj, player):
                        continue

                    if adj.isMountain:
                        continue

                    if tile.army > adj.army:
                        used.add(tile)
                        used.add(adj)
                        self.queue_player_move(player, Move(tile, adj))
                        curMove += 1
                        break

            if curMove >= num_moves:
                break

    def execute_turn(self, run_real_time: bool = False, turn_time: float = 0.5) -> int | None:
        """
        Runs a turn of the sim, and returns None or the player ID of the winner, if the game ended this turn.
        @param run_real_time:
        @param turn_time:
        @return:
        """
        winner = self.setup_and_get_moves(run_real_time, turn_time)

        self.sim.execute_turn(dont_require_all_players_to_move=True)

        gameEndedByUser = False
        for botHost in self.bot_hosts:
            if botHost is None:
                continue
            if botHost.has_viewer and botHost.is_viewer_closed_by_user():
                gameEndedByUser = True

        if self.sim.is_game_over() or gameEndedByUser:
            # run these one last time
            for func in self._between_turns_funcs:
                self._run_between_turns_func(run_real_time, func)
            self.sim.end_game()
            for player in self.sim.players:
                if not player.dead:
                    if winner is None:
                        winner = player.index
                    else:
                        winner = -1
            for botHost in self.bot_hosts:
                if botHost is None:
                    continue
                botHost.notify_game_over()

        if winner == -1:
            winner = None
        return winner

    def setup_and_get_moves(self, run_real_time: bool, turn_time: float) -> Any:
        logbook.info(f'sim starting turn {self.sim.turn}')
        start = time.perf_counter()
        winner = None
        botHost: BotHostBase
        for playerIndex, botHost in enumerate(self.bot_hosts):
            player = self.sim.players[playerIndex]

            if not player.dead and playerIndex not in self.forced_afk_players:
                timeWaste = self.simulated_excess_move_time_wasted_by_player[playerIndex]
                timeWaste -= self.turn_real_time_simulated_update_interval
                if timeWaste < self.update_receive_lag:
                    timeWaste = self.update_receive_lag
                else:
                    logbook.info(f'player{playerIndex} wasted {timeWaste:.3f} of their next moves time.')
                self.simulated_excess_move_time_wasted_by_player[playerIndex] = timeWaste

                if DebugHelper.IS_DEBUGGING and not self.force_lag_turn_even_with_debugger and timeWaste > self.update_receive_lag:
                    logbook.info(f'OVERRIDING timeWaste from {timeWaste:.3f} to {self.update_receive_lag:.3f} due to debugger')
                    timeWaste = self.update_receive_lag

                moveStart = time.perf_counter()
                try:
                    if self.respect_turn_time_limit:
                        fakeTimeReceived = time.time_ns() / NS_CONVERTER - timeWaste
                    else:
                        fakeTimeReceived = time.time_ns() / NS_CONVERTER
                    if not self.init_only:
                        botHost.make_move(player.map,
                                          updateReceivedTime=fakeTimeReceived)  # - timeWaste simulates roll-over lag from moves that took too long to calculate. THIS IMPACTS DEBUGGING, HOWEVER, SO WE SET TO 0 WITH DEBUGGER ATTACHED.
                    else:
                        botHost.receive_update_no_move(player.map, updateReceivedTime=fakeTimeReceived)
                except:
                    raise AssertionError(f'{traceback.format_exc()}\r\n\r\nIMPORT TEST FILES FOR TURN {self.sim.turn} FROM @ {botHost.eklipz_bot.logDirectory}')

                moveTimeTook = time.perf_counter() - moveStart
                logbook.info(f'SimHost: turn {self.sim.sim_map.turn}: player {playerIndex} {self.sim.sim_map.usernames[playerIndex]} took {moveTimeTook:.4f} to move')
                if self.respect_turn_time_limit and moveTimeTook > self.player_move_cutoff_time and not DebugHelper.IS_DEBUGGING:  # and self.sim.sim_map.turn > 20
                    # then we dropped this move.
                    logbook.error(f'~~~~~~SimHost DROPPING MOVE: turn {self.sim.sim_map.turn}: player {playerIndex} {self.sim.sim_map.usernames[playerIndex]} took {moveTimeTook:.4f} to move, dropping!')
                    self.sim.set_next_move(playerIndex, None, force=True)
                    self.dropped_move_counts_by_player[playerIndex] += 1

                # we're now bleeding into the next turn
                self.simulated_excess_move_time_wasted_by_player[playerIndex] += moveTimeTook

            # if we have a move queued explicitly, overwrite their move with the test-forced move.
            if len(self.move_queue[playerIndex]) > 0:
                move = self.move_queue[playerIndex].pop(0)
                if move is not None and self.sim.sim_map.GetTile(move.source.x, move.source.y).player != playerIndex:
                    move = None
                self.sim.set_next_move(playerIndex, move, force=True)
                if self.bot_hosts[playerIndex] is not None:
                    if move is not None:
                        fullArmy = self.sim.sim_map.GetTile(move.source.x, move.source.y).army
                        # the army on these tiles has changed since the Move object was created, fix the army amount.
                        move.army_moved = fullArmy - 1
                        if move.move_half:
                            move.army_moved = fullArmy // 2

                    if not self.do_not_notify_bot_on_move_overrides:
                        self.bot_hosts[playerIndex].eklipz_bot.armyTracker.lastMove = move
                        self.bot_hosts[playerIndex].eklipz_bot.curPath = None
                        self.bot_hosts[playerIndex].eklipz_bot.history.move_history[self.sim.turn] = [move]

                if not self.do_not_notify_bot_on_move_overrides:
                    player = self.sim.players[playerIndex]
                    if player.map is not None:
                        player.map.last_player_index_submitted_move = None
                        if move is not None:
                            player.map.last_player_index_submitted_move = (move.source, move.dest, move.move_half)

        for func in self._between_turns_funcs:
            self._run_between_turns_func(run_real_time, func)

        # these should normally come BEFORE the next map update but AFTER the bots pick their moves
        self.notify_chat_messages()
        self.notify_teammates_tile_pings()

        if run_real_time:
            self.check_for_viewer_events()
            elapsed = time.perf_counter() - start
            if len(self.sim.moves_history) == 0:
                time.sleep(1.0)  # give a brief moment at the first move to allow a right click pause etc.
            self.check_for_viewer_events()
            while elapsed < turn_time and self.frame_skips_queued == 0:
                time.sleep(min(turn_time - elapsed, 0.05))
                self.check_for_viewer_events()
                elapsed = time.perf_counter() - start

            while self.paused and self.frame_skips_queued == 0:
                time.sleep(0.05)
                self.check_for_viewer_events()

            if self.frame_skips_queued > 0:
                self.frame_skips_queued -= 1
        return winner

    def get_player_map(self, player: int = -1) -> MapBase:
        if player == -1:
            player = self.sim.sim_map.player_index

        return self.sim.players[player].map

    def get_bot(self, player: int = -1) -> EklipZBot:
        if player == -1:
            player = self.sim.sim_map.player_index

        return self.bot_hosts[player].eklipz_bot

    def run_between_turns(self, func: typing.Callable):
        self._between_turns_funcs.append(func)

    def assert_last_move(self, player: int, move: str | None):
        pObj = self.sim.players[player]
        actualMove = pObj.move_history[-1]
        if move is None:
            assert actualMove is None
        else:
            srcStr, destStr = move.split('->')
            srcTile, moveHalf = self.get_player_tile_from_move_str(player, srcStr)
            destTile, _ = self.get_player_tile_from_move_str(player, destStr)
            actualStr = f'{actualMove.source.x},{actualMove.source.y}->{actualMove.dest.x},{actualMove.dest.y}'
            assert srcTile.x == actualMove.source.x and srcTile.y == actualMove.source.y \
                and destTile.x == actualMove.dest.x and destTile.y == actualMove.dest.y, \
                f'expected move {move} but bot made {actualStr}'

    def assert_last_move_not_none(self, player: int):
        pObj = self.sim.players[player]
        actualMove = pObj.move_history[-1]
        assert actualMove is not None

    def set_move_assertions(
            self,
            move_assertions: list[_MoveAssertion],
            player: int = -1) -> None:
        """
        Asserts the move a player submits each sim turn, raising AssertionError on the first turn the bot
        diverges so test failures surface at the exact turn play went wrong rather than at end-state asserts
        many turns later.

        Each list element corresponds to one sim turn, in order, starting with the first turn after this is
        called:

        - `None` skips that turn's assertion entirely (and breaks the bare-tile chain described below - the
          next bare tile will not assert a source since position is unknown).
        - A bare `Tile` asserts the move's dest is that tile. When the previous element resolved to a concrete
          destination tile, the move's source is also asserted to be that tile - so a route of consecutive
          hops can be written as a flat sequence of tiles: `[a, b, c]` asserts a move ending at `a`, then
          `a->b`, then `b->c`.
        - A tuple `(expectedSource, expectedDest)` asserts whichever side is not `None`. `None` on a side
          means that side is unconstrained, and an iterable of `Tile`s on a side means any of those tiles is
          acceptable (use when more than one correct destination/source exists for a turn, eg after a
          cancelled move may set the stack back a tile).

        Anywhere a `Tile` is accepted above, an `(x, y)` coordinate pair is accepted too - resolved against
        the true sim map once up front. Bare coordinate pairs chain exactly like bare tiles, so a hop route
        can be written `[((15, 10), (14, 10)), (14, 11), (14, 12)]`.

        A third item in `(expectedSource, expectedDest, move_half)` or `(x, y, move_half)` also checks
        the submitted move's `move_half` flag. Use `True` for a half move or `False` for a full move;
        omitting the flag leaves it unchecked. `(x, y, move_half)` chains like a bare `(x, y)`.

        The asserted move is the one the bot submitted for the turn (`sim.moves`), evaluated before the turn
        resolves, so a move that is subsequently cancelled by a mutual attack still counts as having been
        chosen.

        @param move_assertions: per-turn expected moves as described above.
        @param player: the player whose moves are asserted; defaults to the map player.
        """
        if player == -1:
            player = self.sim.sim_map.player_index
        simMap = self.sim.sim_map
        # UnitTests/test_GameSimulatorMoveAssertions.py::GameSimulatorMoveAssertionsTests.*:
        # Resolve coordinates up front so the per-turn checker only compares tiles and flags.
        self._expected_moves_list = [
            self._normalize_move_assertion_element(element, simMap)
            for element in move_assertions]
        self._expected_moves_index = 0
        self._expected_moves_player = player
        self._expected_moves_prev_dest: Tile | None = None
        self._expected_moves_last_asserted_turn: int = -1
        self.run_between_turns(self._assert_next_expected_move)

    @staticmethod
    def _is_move_assertion_coord_pair(value: object) -> typing.TypeIs[tuple[int, int]]:
        """Return whether a move-assertion entry is an (x, y) coordinate pair rather than a (source, dest) spec."""
        return (isinstance(value, tuple)
                and len(value) == 2
                and isinstance(value[0], int)
                and isinstance(value[1], int))

    @staticmethod
    def _normalize_move_assertion_element(
            element: _MoveAssertion,
            simMap: MapBase) -> _ExpectedMove:
        """Resolve coordinates and preserve the optional move-half expectation."""
        if element is None:
            return None
        if isinstance(element, Tile):
            return element, None
        expectedHalf: bool | None = None
        if len(element) == 3:
            first, second, expectedHalf = element
            if not isinstance(expectedHalf, bool):
                raise TypeError('the third item of a move assertion must be a bool')
        else:
            first, second = element
        if isinstance(first, int) or isinstance(second, int):
            if isinstance(first, int) and isinstance(second, int):
                return simMap.At(first, second), expectedHalf
            raise TypeError('bare move assertion coordinates must both be ints')
        return (
            GameSimulatorHost._normalize_move_assertion_side(first, simMap),
            GameSimulatorHost._normalize_move_assertion_side(second, simMap),
            expectedHalf)

    @staticmethod
    def _normalize_move_assertion_side(
            side: _MoveAssertionSide,
            simMap: MapBase) -> _ExpectedMoveSide:
        """Resolve coordinate pairs on one side of a (source, dest) spec into sim-map tiles."""
        if side is None or isinstance(side, Tile):
            return side
        if GameSimulatorHost._is_move_assertion_coord_pair(side):
            return simMap.At(side[0], side[1])
        return [
            simMap.At(item[0], item[1])
            if GameSimulatorHost._is_move_assertion_coord_pair(item)
            else item
            for item in side]

    def _assert_next_expected_move(self) -> None:
        """Per-turn check registered by set_move_assertions."""
        if self._expected_moves_list is None or self._expected_moves_index >= len(self._expected_moves_list):
            return
        if self.sim.turn == self._expected_moves_last_asserted_turn:
            # run_between_turns funcs get one extra invocation after the game ends on the final turn.
            return
        expected = self._expected_moves_list[self._expected_moves_index]
        self._expected_moves_index += 1
        self._expected_moves_last_asserted_turn = self.sim.turn
        if expected is None:
            self._expected_moves_prev_dest = None
            return
        actualMove: Move | None = self.sim.moves[self._expected_moves_player]
        if len(expected) == 2:
            expectedDest, expectedHalf = expected
            expectedSource = self._expected_moves_prev_dest
        else:
            expectedSource, expectedDest, expectedHalf = expected
        self._expected_moves_prev_dest = expectedDest if isinstance(expectedDest, Tile) else None

        expectedStr = f'{self._expected_side_str(expectedSource)}->{self._expected_side_str(expectedDest)}'
        if expectedHalf is not None:
            expectedStr += f' (move_half={expectedHalf})'
        if actualMove is None:
            raise AssertionError(
                f'turn {self.sim.turn}: expected player {self._expected_moves_player} move {expectedStr} '
                f'but no move was made')
        # UnitTests/test_GameSimulatorMoveAssertions.py::test_half_move_assertions_reject_wrong_move_half
        # Matching coordinates alone do not satisfy an explicit move_half flag.
        if not self._expected_side_matches(expectedSource, actualMove.source) \
                or not self._expected_side_matches(expectedDest, actualMove.dest) \
                or (expectedHalf is not None and actualMove.move_half != expectedHalf):
            actualStr = f'{actualMove.source.x},{actualMove.source.y}->{actualMove.dest.x},{actualMove.dest.y}'
            if expectedHalf is not None:
                actualStr += f' (move_half={actualMove.move_half})'
            raise AssertionError(
                f'turn {self.sim.turn}: expected player {self._expected_moves_player} move {expectedStr} '
                f'but got {actualStr}')

    def _expected_side_matches(
            self,
            expected: Tile | typing.Iterable[Tile] | None,
            actual: Tile) -> bool:
        if expected is None:
            return True
        if isinstance(expected, Tile):
            return expected.x == actual.x and expected.y == actual.y
        return any(t.x == actual.x and t.y == actual.y for t in expected)

    @staticmethod
    def _expected_side_str(expected: Tile | typing.Iterable[Tile] | None) -> str:
        if expected is None:
            return '?'
        if isinstance(expected, Tile):
            return f'{expected.x},{expected.y}'
        return '{' + '|'.join(f'{t.x},{t.y}' for t in expected) + '}'

    def include_assert_no_low_value_gather_crossings(
            self,
            minValue: int = 1,
            player: int = -1) -> None:
        """
        Asserts the given player's submitted move never lands ONTO a friendly tile with
        army <= minValue, raising AssertionError on the first turn it happens.

        Rationale: a gather chain that consolidates correctly walks each path tile exactly
        once, tail-first, so every hop lands on an ungathered tile (army > minValue). A move
        that lands on a friendly tile already drained to <= minValue means the chain was
        walked out of order - a nearer segment was pre-gathered and is now being re-crossed
        late by the consolidating stack, which spends extra turns re-walking drained tiles
        instead of pulling them while they still had army. Either the tiles should have been
        pulled immediately, or left alone entirely.

        The asserted move is the one the bot submitted for the turn (sim.moves), evaluated
        before the turn resolves - the same snapshot set_move_assertions checks.

        @param minValue: the friendly-army ceiling that counts as 'already drained'. Default
            1 = never land on a friendly tile with <= 1 army; pass 2 to additionally forbid
            landing on friendly 2s.
        @param player: the player whose moves are asserted; defaults to the map player.
        """
        if player == -1:
            player = self.sim.sim_map.player_index
        self._no_low_value_gather_min_value = minValue
        self._no_low_value_gather_player = player
        self.run_between_turns(self._assert_no_low_value_gather_crossing)

    def _assert_no_low_value_gather_crossing(self) -> None:
        """Per-turn check registered by include_assert_no_low_value_gather_crossings."""
        move: Move | None = self.sim.moves[self._no_low_value_gather_player]
        if move is None:
            return
        destTile = self.sim.sim_map.GetTile(move.dest.x, move.dest.y)
        if destTile.isNeutral \
                or not self.sim.sim_map.is_tile_on_team_with(destTile, self._no_low_value_gather_player) \
                or destTile.army > self._no_low_value_gather_min_value:
            return
        raise AssertionError(
            f'turn {self.sim.turn}: player {self._no_low_value_gather_player} move '
            f'{move.source.x},{move.source.y}->{move.dest.x},{move.dest.y} lands on friendly tile '
            f'{destTile.x},{destTile.y} with army {destTile.army} (<= {self._no_low_value_gather_min_value}); '
            f'the segment should have been pulled tail-first immediately or left ungathered entirely')

    def get_player_tile_from_move_str(self, player: int, move_str: str) -> typing.Tuple[Tile, bool]:
        """
        returns the move tile, and whether it ended with 'z' indicating move-half.

        @param move_str:
        @return:
        """
        xStr, yStr = move_str.strip().split(',')
        moveHalf = False
        if yStr.strip().endswith('z'):
            moveHalf = True
            yStr = yStr.strip('z ')

        pMap = self.sim.players[player].map
        if pMap is None:
            pMap = self.sim.sim_map
        currentTile = pMap.GetTile(int(xStr), int(yStr))
        return currentTile, moveHalf

    def give_players_perfect_initial_city_information(self):
        # give all players in the game perfect information about each others cities like they would have in a normal game by that turn
        for player in self.sim.players:
            if player.map is None:
                continue
            for i, otherPlayer in enumerate(self.sim.sim_map.players):
                player.map.players[i].cityCount = otherPlayer.cityCount

    def _run_between_turns_func(self, run_real_time: bool, func):
        try:
            func()
        except:
            logbook.error(f'assertion failure while running live, turn {self.sim.turn}')
            logbook.error(traceback.format_exc())
            if run_real_time:
                self.wait_until_viewer_closed_or_time_elapses(3)
            raise

    def enqueue_teammates_tile_ping(self, player: int, tile: Tile):
        self.queued_tile_pings.put((player, tile))

    def enqueue_chat_message(self, player: int, message: str, teamChat: bool):
        self.queued_chat_messages.put((player, message, teamChat))

    def notify_teammates_tile_pings(self):
        bot: BotHostBase
        while not self.queued_tile_pings.empty():
            player, tile = self.queued_tile_pings.get()
            for p, bot in enumerate(self.bot_hosts):
                if p == player or bot is None or bot.eklipz_bot is None:
                    continue
                if self.sim.sim_map.teams[player] == self.sim.sim_map.teams[p]:
                    logbook.info(f'SIM NOTIFYING TILE PING {str(tile)} FROM p{player} TO p{p}')
                    from BotModules.BotComms import BotComms
                    BotComms.notify_tile_ping(bot.eklipz_bot, tile)

    def notify_chat_messages(self):
        bot: BotHostBase
        while not self.queued_chat_messages.empty():
            player, message, teamChat = self.queued_chat_messages.get()
            for p, bot in enumerate(self.bot_hosts):
                if p == player or bot is None or bot.eklipz_bot is None:
                    continue
                if not teamChat or self.sim.sim_map.teams[player] == self.sim.sim_map.teams[p]:
                    chatUpdate = ChatUpdate(self.sim.sim_map.usernames[player], teamChat, message)
                    logbook.info(f'SIM NOTIFYING CHAT {str(chatUpdate)} FROM p{player} TO p{p}')
                    from BotModules.BotComms import BotComms
                    BotComms.notify_chat_message(bot.eklipz_bot, chatUpdate)

    def any_bot_has_viewer_running(self) -> bool:
        for bot in self.bot_hosts:
            if bot is not None and bot.has_viewer and not bot.is_viewer_closed():
                return True

        return False

    def check_for_viewer_events(self):
        for bot in self.bot_hosts:
            if bot is not None and bot.has_viewer:
                bot.check_for_viewer_events()

    def wait_until_viewer_closed_or_time_elapses(self, max_seconds_to_wait: float):
        if not self.any_bot_has_viewer_running():
            return

        start = time.perf_counter()

        logbook.info(f'(WAITING UNTIL YOU CLOSE THE VIEWER OR {max_seconds_to_wait} SECONDS ELAPSES....)')
        while self.frame_skips_queued == 0 and ((self.any_bot_has_viewer_running() and time.perf_counter() - start < max_seconds_to_wait) or self.paused):
            self.check_for_viewer_events()
            time.sleep(0.5)

    def reset_move_queue(self):
        self.move_queue = [[] for player in self.sim.players]
        self.sim.moves = [None for player in self.sim.players]

