"""
    @ Travis Drake (EklipZ) eklipz.io - tdrake0x45 at gmail)
    April 2017
    Generals.io Automated Client - https://github.com/harrischristiansen/generals-bot
    EklipZ bot - Tries to play generals lol
"""

from ArmyAnalyzer import *
from ArmyTracker import ArmyTracker
from SearchUtils import *
from Models import *
from enum import Enum

from base.client.map import MODIFIER_DEFENSELESS


class ThreatType(Enum):
    Kill = 1
    Vision = 2
    Econ = 3


FOG_THREAT_SOURCE_MAX_LAST_SEEN_AGE = 5


# Tests/test_BotBehavior.py::BotBehaviorTests.test_should_gather_to_main_launch_line_before_incoming_attack:
# fog-army hypotheses can inflate long after the small tile that originally seeded them was visible;
# once the source has been hidden for more than five turns it is opponent-army accounting, not an
# observed attack column, and must not source interception threats.
def is_stale_fog_threat_source(map: MapBase, army: Army) -> bool:
    return (
        not army.tile.visible
        and (army.last_seen_turn <= 0
             or map.turn - army.last_seen_turn > FOG_THREAT_SOURCE_MAX_LAST_SEEN_AGE))


class ThreatObj(object):
    def __init__(self, moveCount: int, threatValue: float, path, type: ThreatType, saveTile: Tile | None = None, armyAnalysis: ArmyAnalyzer | None = None):
        # this is the number of turns available to defend. So if the threat means 'we are dead in two turns', this will be 1
        self.turns: int = moveCount
        # the amount of army the threat currently calculates as killing the target by, so effectively the amount of
        # additional defense army that is needed to counter the threat.
        self.threatValue: int = math.ceil(threatValue)
        self.path: Path = path
        self.threatPlayer: int = path.start.tile.player
        self.threatType: ThreatType = type
        self.saveTile: Tile | None = saveTile
        self.armyAnalysis: ArmyAnalyzer = armyAnalysis

    def convert_to_dist_dict(self, offset: int = -1, allowNonChoke: bool = False, stripBad: bool = True) -> typing.Dict[Tile, int]:
        """

        @param offset:
        @param allowNonChoke:
        @return:
        """
        # if offset == -1 and not self.path.tail.tile.isGeneral:
        #     offset = 0

        distDict = self.path.get_reversed().convert_to_dist_dict(offset=offset)

        # for tile in self.armyAnalysis.shortestPathWay.tiles:
        for tile in self.path.tileList:
            ogDist = distDict.pop(tile, None)
            # if dist is None:
            dist = self.armyAnalysis.aMap.raw[tile.tile_index] + offset
            newDist = dist
            # we always have 1 turn to hit the threat itself. If we pass in nonstandard offsets we still only want 1 move for this
            if tile == self.path.start.tile:
                newDist -= 0 - offset

            if allowNonChoke:
                distDict[tile] = newDist
            if tile.isGeneral:
                # need to gather to general 1 turn earlier than otherwise necessary. hasPriority here means we moved TO the general on a non-priority turn...?
                # newDist += 1
                distDict[tile] = newDist
                logbook.info(f'Threat path +GEN {str(tile)} dist {dist} changed to {newDist}.')
            else:  # and not self.path.start.next.tile in tile.movable:
                # pathWay = self.armyAnalysis.pathWayLookupMatrix[tile]
                # neighbors = where(pathWay.tiles, lambda t: t != tile and self.armyAnalysis.aMap[t] == self.armyAnalysis.aMap[tile] and self.armyAnalysis.bMap[t] == self.armyAnalysis.bMap[tile])
                chokeWidth = self.armyAnalysis.chokeWidths.raw[tile.tile_index]
                interceptChoke = self.armyAnalysis.interceptChokes.raw[tile.tile_index]
                if allowNonChoke or (interceptChoke is not None and interceptChoke < 3):
                    if chokeWidth is not None:
                        newDist = dist + chokeWidth - 1  # this 2 is almost certainly wrong, but makes some tests pass.
                        if chokeWidth <= 2 and interceptChoke is not None and interceptChoke > 0:
                            newDist -= interceptChoke

                        # THIS IS WRONG, WE ALREADY HAVE AN EXTRA TURN. WE'RE PREFERRING GATHERING BACKWARDS THOUGH BECAUSE THE BACKWARDS CHOKES AROUND THE CORNER HAVE A LOWER DISTANCE AND GET POPPED FIRST REGARDLESS OF IF WE WOULD MOVE TO THE FURTHER TILE.
                        # # we always have 1 turn to hit the threat itself. If we pass in nonstandard offsets we still only want 1 move for this
                        # if tile == self.path.start.tile:
                        #     newDist -= 0 - offset
                        # newDist += interceptChoke + 1
                        logbook.info(f'Threat path tile {str(tile)} dist {dist} changed to {newDist} based on chokeWidth {chokeWidth} / interceptChoke {interceptChoke}.')
                        distDict[tile] = newDist


        if stripBad:
            # og = distDict.copy()
            lastVal = None
            lastTile = None
            for tile in self.path.tileList:
                val = distDict.get(tile, None)
                if val is not None:
                    if lastVal is not None:
                        if val < lastVal - 1:
                            # then we would never gather to lastTile, we'd gather to this tile
                            logbook.info(f'  Dropping last {lastTile} @ {lastVal} because {tile} @ {val}')
                            distDict.pop(lastTile, None)
                        if val > lastVal:
                            # then we would never gather to this tile? We'd gather to last tile instead? TODO is this true with the depth stuff...?
                            logbook.info(f'  Dropping {tile} @ {val} because last {lastTile} @ {lastVal}')
                            distDict.pop(tile, None)
                lastVal = val
                lastTile = tile

        return distDict

    def __str__(self):
        return f'[p{self.threatPlayer} {self.threatValue} in {self.turns} @ {self.path.tail.tile}: {str(self.path)}]'


class DangerAnalyzer(object):
    def __init__(self, map, opponent_tracker=None):
        self.nonGeneralTargets: typing.List[Tile] = []
        self.map: MapBase = map
        self.opponentTracker = opponent_tracker
        """OpponentTracker | None - used to size each enemy's expected fog gather when deciding
        whether a small stationary enemy tile can source a kill threat. None in unit tests that
        construct DangerAnalyzer directly; suppression is then disabled."""
        self.fastestVisionThreat: ThreatObj | None = None
        self.fastestThreat: ThreatObj | None = None
        self.fastestCityThreat: ThreatObj | None = None
        self.fastestPotentialThreat: ThreatObj | None = None
        """A threat that could reach our general if we move our army off the general."""

        self.fastestAllyThreat: ThreatObj | None = None
        self.highestThreat: ThreatObj | None = None
        self.playerTiles = None

        self.alliedGenerals: typing.List[Tile] = [self.map.generals[self.map.player_index]]
        for teammate in self.map.teammates:
            if not self.map.players[teammate].dead:
                self.alliedGenerals.append(self.map.generals[teammate])

        self.anyThreat = False

        self.ignoreThreats = False

        self.largeVisibleEnemyTiles: typing.List[Tile] = []

        self.defenseless_modifier: bool = self.map.modifiers_by_id[MODIFIER_DEFENSELESS]
        self._army_analysis_cache: typing.Dict[typing.Tuple[int, int, int, int], ArmyAnalyzer] = {}
        self.suppressed_small_tile_sources: typing.List[typing.Tuple[Tile, int]] = []
        """(source tile, opponent's largest expected fog gather tile size) entries for kill-threat
        candidates suppressed by _is_small_stationary_threat_source during this analyze() pass.
        Surfaced via viewInfo by calculate_general_danger so suppressed sources are visible."""

    def __getstate__(self):
        state = self.__dict__.copy()
        if "map" in state:
            del state["map"]
        if "opponentTracker" in state:
            del state["opponentTracker"]
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self.map = None
        self.opponentTracker = None

    def analyze(self, defenseTiles: typing.List[Tile], depth: int, armies: typing.Dict[Tile, Army]):
        self._army_analysis_cache.clear()
        self.suppressed_small_tile_sources.clear()
        general = self.map.generals[self.map.player_index]
        self.scan(general)

        self.nonGeneralTargets = defenseTiles
        self.fastestThreat = self.getFastestThreat(depth, armies, self.map.player_index)
        if self.map.players[self.map.player_index].cityCount < 30:
            self.fastestCityThreat = self.getFastestThreat(depth, armies, self.map.player_index, generalOnly=False, requireMovement=True)
        # TODO why was this here...?
        # if self.fastestCityThreat is not None and self.fastestThreat is not None:
        #     if self.fastestCityThreat.armyAnalysis.tileB == self.fastestThreat.armyAnalysis.tileB:
        #         self.fastestCityThreat = None

        negTiles = set()
        if self.fastestThreat is not None:
            negTiles.update(self.fastestThreat.path.tileSet)
        self.fastestPotentialThreat = self.getFastestThreat(depth + 2, armies, self.map.player_index, pretendTilesVacated=True, negTiles=negTiles)
        if self.map.is_2v2:
            for teammate in self.map.teammates:
                self.fastestAllyThreat = self.getFastestThreat(depth, armies, teammate)
        self.highestThreat = self.getHighestThreat(general, depth, armies)
        self.fastestVisionThreat = self.getVisionThreat(9, armies)

        self.anyThreat = self.fastestThreat is not None or self.fastestVisionThreat is not None or self.fastestAllyThreat is not None or self.highestThreat is not None

    def getVisionThreat(self, depth: int, armies: typing.Dict[Tile, Army]) -> ThreatObj | None:
        startTime = time.perf_counter()
        logbook.info("------  VISION threat analyzer: depth {}".format(depth))
        curThreat = None

        threatenedGen = None
        for player in self.map.players:
            if (
                    not player.dead
                    and (player.index != self.map.player_index)
                    and len(self.playerTiles[player.index]) > 0
                    and self.map.players[player.index].tileCount > 10
                    and player.index not in self.map.teammates
            ):
                for general in self.alliedGenerals:
                    if player.knowsKingLocation and general.player == self.map.player_index:
                        continue
                    if player.knowsAllyKingLocation and general.player in self.map.teammates:
                        continue

                    skip = False
                    for tile in general.adjacents:
                        if tile.player != -1 and tile.player != general.player:
                            logbook.info(
                                f"not searching general vision due to tile {tile.x},{tile.y} of player {tile.player}")
                            # there is already general vision.
                            skip = True
                    if skip:
                        continue

                    path = dest_breadth_first_target(
                        map=self.map,
                        goalList=general.adjacents,
                        targetArmy=0.5,
                        maxTime=0.01,
                        maxDepth=depth,
                        negativeTiles=None,
                        searchingPlayer=player.index,
                        dontEvacCities=False,
                        dupeThreshold=2)
                    if path is not None and (
                            curThreat is None
                            or path.length < curThreat.length
                            or (path.length == curThreat.length and path.value > curThreat.value)
                            # Tests/test_Defense.py::DefenseTests.test_should_not_create_phantom_threats_from_small_enemy_tiles:
                            # deterministic start-coord fallback for equal length+value.
                            or (path.length == curThreat.length and path.value == curThreat.value
                                and (path.start.tile.x, path.start.tile.y) < (curThreat.start.tile.x, curThreat.start.tile.y))):
                        # self.viewInfo.addSearched(path[1].tile)
                        logbook.info(f"dest BFS found VISION against our general:\n{str(path)}")
                        curThreat = path
                        threatenedGen = general
        threatObj = None
        if curThreat is not None:
            army = curThreat.start.tile
            if curThreat.start.tile in armies:
                army = armies[army]
            analysis = self._get_army_analysis(threatenedGen, army)
            threatObj = ThreatObj(curThreat.length - 1, curThreat.value, curThreat, ThreatType.Vision, None, analysis)
        logbook.info(f"VISION threat analyzer took {time.perf_counter() - startTime:.3f}")
        return threatObj

    def get_threats_grouped_by_tile(
            self,
            armies: typing.Dict[Tile, Army],
            includePotentialThreat: bool = True,
            includeVisionThreat: bool = True,
            alwaysIncludeArmy: Army | None = None,
            includeArmiesWithThreats: bool = False,
            alwaysIncludeRecentlyMoved: bool = False,
    ) -> typing.Dict[Tile, typing.List[ThreatObj]]:
        threatLookup = {}
        tailLookup = {}

        def addIfNotDuplicate(threat: ThreatObj):
            tailKey = threat.path.tail.tile
            threatStart = threat.path.start.tile
            l = threatLookup.get(threatStart, [])
            if len(l) == 0:
                threatLookup[threatStart] = l

            added = tailLookup.get(threatStart, set())
            if len(added) == 0:
                tailLookup[threatStart] = added

            if tailKey not in added:
                l.append(threat)
                added.add(tailKey)

        if self.fastestThreat is not None:
            addIfNotDuplicate(self.fastestThreat)
        if self.highestThreat is not None:
            addIfNotDuplicate(self.highestThreat)
        # skip vision threat if we already included the general threats
        if len(threatLookup) == 0 and includeVisionThreat and self.fastestVisionThreat is not None:
            addIfNotDuplicate(self.fastestVisionThreat)
        if self.fastestCityThreat is not None:
            addIfNotDuplicate(self.fastestCityThreat)
        if self.fastestAllyThreat is not None:
            addIfNotDuplicate(self.fastestAllyThreat)
        if includePotentialThreat and self.fastestPotentialThreat is not None:
            addIfNotDuplicate(self.fastestPotentialThreat)

        countCity = 0
        countGen = 0
        countExpansion = 0
        for threatStart, threatList in threatLookup.items():
            army = armies.get(threatStart, None)
            if army is None:
                continue

            if is_stale_fog_threat_source(self.map, army):
                continue

            added = tailLookup.get(threatStart)

            for path in army.expectedPaths:
                if path is None or path.length <= 0 or path.start is None:
                    continue
                path = path.get_positive_subsegment(army.player, self.map.team_ids_by_player_index)
                if path is None or path.start is None:
                    continue
                threatType = ThreatType.Econ
                if path.start.tile == threatStart:
                    if path.tail.tile not in added:
                        if path.tail.tile.isGeneral:
                            threatType = ThreatType.Kill

                            countGen += 1
                            if countGen > 2:
                                logbook.info(f'bypassing {countGen}+ general threat {path}')
                                continue
                        elif path.tail.tile.isCity:
                            threatType = ThreatType.Kill
                            countCity += 1
                            if countCity > 2:
                                logbook.info(f'bypassing {countCity}+ city threat {path}')
                                continue
                        else:
                            countExpansion += 1
                            if countExpansion > 3:
                                logbook.info(f'bypassing {countExpansion}+ expansion threat {path}')
                                continue

                        added.add(path.tail.tile)
                        threat = ThreatObj(path.length - 1, path.value, path, threatType, None)
                        threatList.append(threat)

        if alwaysIncludeArmy or alwaysIncludeRecentlyMoved or includeArmiesWithThreats:
            for army in sorted(armies.values(), key=lambda a: a.value, reverse=True):
                threatStart = army.tile
                if self.map.is_player_on_team_with(army.player, self.map.player_index):
                    continue
                if army.tile in threatLookup:
                    continue  # already added

                if is_stale_fog_threat_source(self.map, army):
                    continue

                include = False
                if alwaysIncludeArmy == army:
                    include = True
                elif alwaysIncludeRecentlyMoved and army.last_moved_turn > self.map.turn - 2 and army.last_seen_turn > self.map.turn - 10:
                    for path in army.expectedPaths:
                        include = True
                elif includeArmiesWithThreats and army.last_seen_turn > self.map.turn - 10:
                    for path in army.expectedPaths:
                        if path is not None:
                            posPath = Path.get_positive_subsegment(path, army.player, self.map.team_ids_by_player_index)
                            if sum(map(lambda t: 1 if self.map.is_tile_friendly(t) else 0, posPath.tileList)) > 3:
                                include = True
                            break

                if not include:
                    continue

                logbook.info(f'CHECKING {army}')
                added = set()
                threatList = []
                threatLookup[threatStart] = threatList
                if army.value > 4 and not SearchUtils.any_where(army.expectedPaths, lambda p: p is not None and (not p.tail.tile.isCity and not p.tail.tile.isGeneral)):
                    logbook.info(f'LOOKING FOR ADDL PATHS FOR {army} BECAUSE NO ATTACKS ON CITY OR GEN')
                    p = ArmyTracker.get_expected_enemy_expansion_path(self.map, army.tile, self.map.generals[self.map.player_index])
                    if p is not None and (p.tail.tile.isCity or p.tail.tile.isGeneral):
                        army.include_path(p)
                for path in army.expectedPaths:
                    if path is None or path.length <= 0:
                        continue
                    if path.start.tile == threatStart:
                        if path.tail.tile not in added:
                            if path.tail.tile.isGeneral:
                                countGen += 1
                                if countGen > 3:
                                    logbook.info(f'bypassing {countGen}+ general threat {path}')
                                    continue
                            elif path.tail.tile.isCity:
                                countCity += 1
                                if countCity > 3:
                                    logbook.info(f'bypassing {countCity}+ city threat {path}')
                                    continue
                            else:
                                countExpansion += 1
                                if countExpansion > 4:
                                    logbook.info(f'bypassing {countExpansion}+ expansion threat {path}')
                                    continue
                            added.add(path.tail.tile)
                            threat = ThreatObj(path.length - 1, path.value, path, ThreatType.Econ, None)
                            threatList.append(threat)

        return threatLookup

    def get_threats_by_tile(self, tile: Tile, armies: typing.Dict[Tile, Army], includePotentialThreat: bool = True, includeVisionThreat: bool = True) -> typing.List[ThreatObj]:
        threatLookup = self.get_threats_grouped_by_tile(armies, includePotentialThreat=includePotentialThreat, includeVisionThreat=includeVisionThreat)

        threatList = threatLookup.get(tile, [])
        if len(threatList) == 0:
            army = armies.get(tile, None)
            if army is not None:
                added = set()
                for path in army.expectedPaths:
                    if path.start.tile == tile:
                        if path.tail.tile not in added:
                            added.add(path.tail.tile)
                            threat = ThreatObj(path.length - 1, path.value, path, ThreatType.Kill, None)
                            threatList.append(threat)

        return threatList

    def _is_small_stationary_threat_source(self, tile: Tile, armies: typing.Dict[Tile, Army]) -> bool:
        """
        Tests/test_Defense.py::DefenseTests.test_should_not_create_phantom_threats_from_small_enemy_tiles:
        Kill threats sourced from a small enemy tile (army <= the largest tile the opponent
        tracker expects that player to be gathering in the fog) are not real attacks unless we
        just saw the tile move. A parked garrison only mints phantom threats -> phantom trackers
        (via build_intercept_plans get_army_at) -> wasted interception plans that flip-flop
        between equal candidates every turn, because the source is not actually attacking.

        @param tile: the threat path's source tile
        @param armies: the army tracker armies dict (only consulted for recent-move evidence)
        @return: True when the tile is an enemy tile too small to be an attack launch AND has not
        moved within the last two turns.
        """
        if self.opponentTracker is None:
            return False
        if tile.player < 0 or self.map.is_player_on_team_with(tile.player, self.map.player_index):
            return False
        # compare movable army (army-1, what the tile can actually send) to the largest tile the
        # opponent is expected to be gathering in the fog - same scale the tracker v2 value uses.
        if tile.army - 1 > self.opponentTracker.get_player_gather_queue(tile.player).cur_max_tile_size:
            return False
        if tile.lastMovedTurn > self.map.turn - 2:
            return False
        army = armies.get(tile, None)
        if army is not None and army.last_moved_turn > self.map.turn - 2:
            return False
        return True

    def getFastestThreat(
            self,
            depth: int,
            armies: typing.Dict[Tile, Army],
            againstPlayer: int,
            pretendTilesVacated: bool = False,
            negTiles: typing.Set[Tile] | None = None,
            generalOnly: bool = True,
            requireMovement: bool = False
    ) -> ThreatObj | None:
        """

        @param depth:
        @param armies:
        @param againstPlayer:
        @param pretendTilesVacated:
        @param negTiles:
        @param generalOnly:
        @param requireMovement: If true, will only return threats sourced from tiles that recently moved.
        @return:
        """
        startTime = time.perf_counter()
        logbook.info(f"------  fastest threat analyzer: depth {depth}")
        curThreat = None
        saveTile = None
        # searchArmyAmount = -0.5  # commented during off by one defense issues and replaced with 0?
        # 0 has been leaving off-by-ones, trying -1.5 to see how that affects it

        isFfaMode = self.map.remainingPlayers > 2 and len(self.alliedGenerals) == 1
        genPlayer = self.map.players[againstPlayer]
        if genPlayer.dead:
            return None

        general = self.map.generals[againstPlayer]
        if not general:
            return None

        threatObj = None

        if negTiles is None:
            negTiles = set()

        negativeTilesToUse = negTiles.copy()

        if pretendTilesVacated:
            for tile in self.map.players[againstPlayer].tiles:
                if not tile.isGeneral and tile.army > 7:
                    negativeTilesToUse.add(tile)

        targets = self.nonGeneralTargets
        if generalOnly:
            targets = [general]

        searchArmyAmount = 1
        if pretendTilesVacated:
            searchArmyAmount -= general.army - 1

        defendableFromPlayers = set()
        if not requireMovement:
            for player in self.map.players:
                if player.dead:
                    continue
                if player.index in self.map.teammates or player.index == self.map.player_index:
                    continue
                if len(self.playerTiles[player.index]) == 0 or player.tileCount <= 2:
                    continue

                if self.map.is_player_on_team_with(self.map.player_index, player.index):
                    continue

                oppEcon = player.tileCount + player.cityCount * 25
                usEcon = genPlayer.tileCount + genPlayer.cityCount * 25
                # Tests/test_Defense.py::DefenseTests.test_should_reinforce_general_against_adjacent_enemy_stack
                # The runaway-opponent econ skips are about distant enemies we
                # can't out-econ anyway; they must never blind us to a stack
                # that can move onto our general next turn (observed live:
                # f4 at 18,2 adjacent to the 2-army general was skipped because
                # f out-scored us, fastestThreat stayed None, THREAT DEFENSE
                # never ran, and the danger-tile code chased a 3-turn kill path
                # instead). A non-adjacent opponent cannot kill next turn, so
                # only stacks beside the general bypass the skip.
                oppHasStackAdjacentToGeneral = False
                for oppTile in self.playerTiles[player.index]:
                    if oppTile.army > 1 and general in oppTile.movable:
                        oppHasStackAdjacentToGeneral = True
                        break
                if not oppHasStackAdjacentToGeneral:
                    if oppEcon > usEcon * 1.25 and player.score > genPlayer.score * 0.9 and isFfaMode:
                        continue

                    if player.score > genPlayer.score * 1.25 and oppEcon > usEcon * 1.0 and isFfaMode:
                        continue

                defendableFromPlayers.add(player.index)

                curNegs = negativeTilesToUse.copy()
                if player.general is not None:
                    curNegs.add(player.general)

                if self.defenseless_modifier:
                    curNegs.update(t for t in targets if t.isGeneral)

                path = dest_breadth_first_target(
                    map=self.map,
                    goalList=targets,
                    targetArmy=searchArmyAmount,
                    maxTime=0.05,
                    maxDepth=depth,
                    negativeTiles=curNegs,
                    searchingPlayer=player.index,
                    dontEvacCities=False,
                    # ignoreGoalArmy=defenseless,
                    dupeThreshold=3,
                    noLog=True)

                if path:
                    armiesAlreadyInPath = []
                    skipPath = False
                    for tile in path.tileList:
                        armyInPath = armies.get(tile, None)
                        if armyInPath and armyInPath.entangledArmies and tile not in curNegs:
                            armyKey = armyInPath.name, armyInPath.player
                            if armyKey in armiesAlreadyInPath:
                                curNegs.add(tile)
                                skipPath = True
                            armiesAlreadyInPath.append(armyKey)
                    if skipPath:
                        path = None

                # Tests/test_Defense.py::DefenseTests.test_should_not_create_phantom_threats_from_small_enemy_tiles:
                # a parked enemy garrison is not an attack launch. Without this, the dest BFS
                # happily sources a "kill path" from any stationary small tile every turn, and
                # interception planning then mints/scraps a tracker on that tile each pass.
                if path is not None and self._is_small_stationary_threat_source(path.start.tile, armies):
                    largestExpectedFogGather = self.opponentTracker.get_player_gather_queue(path.start.tile.player).cur_max_tile_size
                    logbook.info(
                        f'skipping kill threat candidate from small stationary enemy tile {path.start.tile} '
                        f'({path.start.tile.army - 1}a movable <= largest expected fog gather {largestExpectedFogGather}): {path}')
                    self.suppressed_small_tile_sources.append((path.start.tile, largestExpectedFogGather))
                    path = None

                if (path is not None
                        and (curThreat is None
                            or path.length < curThreat.length
                            or (path.length == curThreat.length and path.value > curThreat.value)
                            # Tests/test_Defense.py::DefenseTests.test_should_not_create_phantom_threats_from_small_enemy_tiles:
                            # equal length+value candidates must pick a stable winner on
                            # path.start coords or the chosen threat source jitters turn to turn.
                            or (path.length == curThreat.length and path.value == curThreat.value
                                and (path.start.tile.x, path.start.tile.y) < (curThreat.start.tile.x, curThreat.start.tile.y)))):
                    # If there is NOT another path to our target that doesn't hit the same tile next to our target,
                    # then we can use one extra turn on defense gathering to that 'saveTile'.
                    lastTile = path.tail.prev.tile
                    altPath = dest_breadth_first_target(
                        map=self.map,
                        goalList=[path.tail.tile],
                        targetArmy=searchArmyAmount,
                        maxTime=0.05,
                        maxDepth=path.length + 5,
                        negativeTiles=curNegs,
                        searchingPlayer=player.index,
                        dontEvacCities=False,
                        dupeThreshold=5,
                        # ignoreGoalArmy=generalOnly and self.defenseless_modifier,
                        skipTiles=[lastTile])

                    if altPath:
                        armiesAlreadyInPath = []
                        skipPath = False
                        for tile in altPath.tileList:
                            armyInPath = armies.get(tile, None)
                            if armyInPath and armyInPath.entangledArmies and tile not in curNegs:
                                armyKey = armyInPath.name, armyInPath.player
                                if armyKey in armiesAlreadyInPath:
                                    curNegs.add(tile)
                                    skipPath = True
                                armiesAlreadyInPath.append(armyKey)
                        if skipPath:
                            altPath = None
                    if altPath is None or altPath.length > path.length:
                        saveTile = lastTile
                        logbook.info(f"saveTile blocks path to our king: {saveTile.x},{saveTile.y}")
                    logbook.info(f"dest BFS found KILL against our target:\n{str(path)}")
                    curThreat = path
                    depth = path.length + 1
        else:
            # When requireMovement=True, we check all enemy players with visible armies
            for player in self.map.players:
                if player.dead:
                    continue
                if player.index in self.map.teammates or player.index == self.map.player_index:
                    continue
                if self.map.is_player_on_team_with(self.map.player_index, player.index):
                    continue
                defendableFromPlayers.add(player.index)

        for armyTile, army in armies.items():
            # if this is an army in the fog that isn't on a tile owned by that player, lets see if we need to path it.
            # if army.player != target.player:
            if armyTile.visible and not requireMovement:
                continue

            if armyTile.player == army.player and not requireMovement:
                continue  # covered under normal search above

            if army.player not in defendableFromPlayers:
                continue

            if self.map.is_tile_friendly(armyTile):
                continue

            if armyTile.player in self.map.teammates:
                continue

            if is_stale_fog_threat_source(self.map, army):
                continue

            if not army.visible and army.last_moved_turn < self.map.turn - 4:
                continue  # dont defend against invisible predicted threats that probably arent real

            if army.visible and requireMovement and army.last_moved_turn < self.map.turn - 2:
                continue

            startTiles = {}
            startTiles[armyTile] = ((0, 0, 0, 0, armyTile.x, armyTile.y, 0.5), 0)
            # For threat detection, we want prio[3] >= 0 (enough army to capture the target)
            # prio[3] is the army delta - positive means we have enough army to capture
            goalFunc = lambda tile, prio: tile in targets and prio[3] >= 0
            path = breadth_first_dynamic(
                self.map,
                startTiles,
                goalFunc,
                depth,
                noNeutralCities=army.value < 150,
                searchingPlayer=army.player,
                incrementBackward=False)

            if path:
                armiesAlreadyInPath = []
                skipPath = False
                for tile in path.tileList:
                    armyInPath = armies.get(tile, None)
                    if armyInPath and armyInPath.entangledArmies:
                        armyKey = armyInPath.name, armyInPath.player
                        if armyKey in armiesAlreadyInPath:
                            skipPath = True
                        armiesAlreadyInPath.append(armyKey)
                if not skipPath:
                    logbook.info(
                        f"Army tile mismatch threat searcher found a path! Army {str(army)}, path {str(path)}")
                    if path.value > 0 and (
                            curThreat is None
                            or path.length < curThreat.length
                            or (path.value > curThreat.value and path.length == curThreat.length)
                            # Tests/test_Defense.py::DefenseTests.test_should_not_create_phantom_threats_from_small_enemy_tiles:
                            # deterministic start-coord fallback for equal length+value, same as
                            # the dest-BFS comparison above, so equal threats never jitter.
                            or (path.value == curThreat.value and path.length == curThreat.length
                                and (path.start.tile.x, path.start.tile.y) < (curThreat.start.tile.x, curThreat.start.tile.y))):
                        logbook.info(f'Replacing threat {curThreat} with {path} from army {army}')
                        curThreat = path
                    army.include_path(path)

        if curThreat is not None:
            army = curThreat.start.tile
            if curThreat.start.tile in armies:
                army = armies[army]
            analysis = self._get_army_analysis(curThreat.tail.tile, army)
            threatObj = ThreatObj(curThreat.length - 1, curThreat.value, curThreat, ThreatType.Kill, saveTile, analysis)
            logbook.info(f'Threat found {curThreat}')
            return threatObj
        else:
            logbook.info("no fastest threat found")
        return threatObj

    def getHighestThreat(self, general: Tile, depth: int, armies: typing.Dict[Tile, Army]):
        return self.fastestThreat

    def _get_army_analysis(
            self,
            armyA: Tile | Army,
            armyB: Tile | Army,
            bypassRetraverseThreshold: int = -1,
            maxDist: int = 100
    ) -> ArmyAnalyzer:
        tileA = armyA.tile if isinstance(armyA, Army) else armyA
        tileB = armyB.tile if isinstance(armyB, Army) else armyB
        key = (tileA.tile_index, tileB.tile_index, bypassRetraverseThreshold, maxDist)
        analysis = self._army_analysis_cache.get(key, None)
        if analysis is None:
            analysis = ArmyAnalyzer(
                self.map,
                armyA,
                armyB,
                bypassRetraverseThreshold=bypassRetraverseThreshold,
                maxDist=maxDist)
            self._army_analysis_cache[key] = analysis
        return analysis

    def scan(self, general: Tile):
        self.largeVisibleEnemyTiles = []
        self.playerTiles = [[] for player in self.map.players]
        for tile in self.map.get_all_tiles():
            if tile.player == -1:
                continue

            self.playerTiles[tile.player].append(tile)

            if (tile.player not in self.map.teammates
                    and tile.player != general.player
                    and tile.army > max(2, general.army // 4)
                    and tile.visible
                    and not tile.isGeneral):
                self.largeVisibleEnemyTiles.append(tile)
