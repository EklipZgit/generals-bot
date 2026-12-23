import logbook
import typing

import DebugHelper
import SearchUtils
from Algorithms.LoopDetector import LoopDetector, LoopScoreResult
from BoardAnalyzer import BoardAnalyzer
from Interfaces import MapMatrixInterface
from MapMatrix import MapMatrix
from SearchUtils import Counter
from Utils import ScaleUtils
from base.client.map import MapBase, Tile, Player


class CityScoreData(object):
    __slots__ = (
        'tile',
        'city_expandability_score',
        'city_defensability_score',
        'city_general_defense_score',
        'city_relevance_score',
        'intergeneral_distance_differential',
        'general_distances_ratio',
        'raw_general_distances_ratio',
        'general_distances_ratio_squared_capped',
        'friendly_city_nearby_score',
        'enemy_city_nearby_score',
        'neutral_city_nearby_score',
        'neighboring_city_relevance',
        'distance_from_player_general',
        'distance_from_enemy_general',
        'intergeneral_distance_through_city',
        'loop_exploitability',
        'loop_exploitability_factor',
    )

    def __init__(self, tile: Tile):
        self.tile: Tile = tile
        self.city_expandability_score: float = 0.0
        """How much the city opens up our generals expansion"""
        self.city_defensability_score: float = 0.0
        """How defendable the city appears to be"""
        self.city_general_defense_score: float = 0.0
        """How much the city helps us defend our general"""
        self.city_relevance_score: float = 0.0
        """How relevant the cities position is to the game"""

        # other data, everything below is intermediate data used to calculate the scores above
        self.intergeneral_distance_differential: int = 0
        """The difference between the path through the city between gens, and the current map shortest path.
        If this value is positive, it decreased the shortest path by that much.
        If the difference is negative, the amount negative indicates how 'out of the way' of the main path the city is.
        Measured in moves from both generals so 1 off the main path with be -2, then -4. Odd numbers cant exist.
        """

        self.general_distances_ratio: float = 1.0
        """1.0 means equadistant from enemy and player. 3.0 means 3x closer to enemy than player. 0.3333 = 3x closer to player than enemy.
        Neutral loop-exploitable cities include the loop distance multiplier; raw_general_distances_ratio does not."""

        self.raw_general_distances_ratio: float = 1.0
        """True player-general distance divided by true enemy-general distance, without loop exploitability inflation."""

        self.general_distances_ratio_squared_capped: float = 1.0
        """Squared and 0.1 capped general_distances_ratio, to make it much more extreme weighting without over-prioritizing cities behind us"""

        self.friendly_city_nearby_score: int = 0
        """how many friendly cities are nearby scored by distance to friendly cities(gen) in tiles weighted by intergen distance.
        A single friendly city directly next to the city will score as 1/3 the distance between generals."""
        self.enemy_city_nearby_score: int = 0
        """how many enemy cities are nearby scored by distance to friendly cities(gen) in tiles weighted by intergen distance.
        A single enemy city directly next to the city will score as 1/3 the distance between generals."""
        self.neutral_city_nearby_score: int = 0
        """how many enemy cities are nearby scored by distance to friendly cities(gen) in tiles weighted by intergen distance.
        A single neutral city directly next to the city will score as 1/3 the distance between generals."""

        self.neighboring_city_relevance: float = 0
        """Cumulative score of nearby friendly cities vs nearby enemy cities"""

        self.distance_from_player_general: int = 1000
        self.distance_from_enemy_general: int = 1000
        self.intergeneral_distance_through_city: int = 1000

        self.loop_exploitability: int = 0
        """Total loop-attack exploitability found for this city against our general + frontier owned cities."""
        self.loop_exploitability_factor: float = 1.0
        """(64 + loop_exploitability) / 64 distance multiplier - a loop-vulnerable city is scored
        as this many times further from our general than it really is (equiv. closer to the enemy)."""

    def get_weighted_neutral_value(self, log: bool = True) -> float:
        totalScore = self.city_defensability_score * self.city_relevance_score * self.city_expandability_score * self.city_general_defense_score
        totalScore = totalScore
        if log and DebugHelper.is_debug_or_unit_test_mode():
            logbook.info(f"cityScore neut {self.tile.x},{self.tile.y}: re{self.city_relevance_score:.4f}, ex{self.city_expandability_score:.4f}, def{self.city_defensability_score:.4f}, gdef{self.city_general_defense_score:.4f}, tot{totalScore:.3f}")
        return totalScore

    def get_weighted_enemy_capture_value(self, log: bool = True) -> float:
        totalScore = self.city_defensability_score * self.city_relevance_score
        if not self.tile.discovered:
            totalScore = totalScore / 2
        if log and DebugHelper.is_debug_or_unit_test_mode():
            logbook.info(f"cityScore enemy {self.tile.x},{self.tile.y}: re{self.city_relevance_score:.4f}, def{self.city_defensability_score:.4f}, tot{totalScore:.3f}")
        return totalScore


class CityAnalyzer(object):
    def __init__(self, map: MapBase, playerGeneral: Tile):
        self.map: MapBase = map
        self.general: Tile = playerGeneral
        self.city_scores: typing.Dict[Tile, CityScoreData] = {}
        self.player_city_scores: typing.Dict[Tile, CityScoreData] = {}
        self.enemy_city_scores: typing.Dict[Tile, CityScoreData] = {}
        self.undiscovered_mountain_scores: typing.Dict[Tile, CityScoreData] = {}
        self.owned_contested_cities: typing.Set[Tile] = set()
        """Contains all player owned cities that have been recently contested."""

        self.enemy_contested_cities: typing.Set[Tile] = set()
        """Contains all player owned cities that have been recently contested."""

        self.cities_in_play: typing.Set[Tile] = set()
        """Contains cities that are not further from the enemy general than our general is from the enemy general.
        These are cities that are relevant for defensive spanning trees and central defense point calculations."""
        self.last_scan_turn: int = -1

        self.large_neutral_negatives: typing.Set[Tile] = set()
        """Contains large negative neutral tiles (value / distance to your land > 4; equivalent to 2 econ per turn for capturing them and returning.)"""

        self.reachability_costs_matrix: MapMatrixInterface[int] = None
        self.reachable_from_matrix: MapMatrixInterface[Tile | None] = None

        self.last_targeted_neut_city: Tile | None = None
        self.win_condition_analyzer = None

        self._loop_detector: LoopDetector | None = LoopDetector(map)
        self._loop_analysis_cache: typing.Dict[Tile, LoopScoreResult] = {}
        """Per-neutral-city loop exploitability, invalidated via reset_reachability (pathability
        changes - city captures / discovered city ownership flips) and by the
        distance_mapper.resets_total generation check in re_scan."""
        self._enemy_loop_analysis_cache: typing.Dict[Tile, LoopScoreResult] = {}
        """Per-enemy-city loop exploitability against the PREDICTED enemy general only
        (the sole enemy-side anchor now) - how loop-abusable a city is for whoever holds
        it, i.e. how well WE could dance a recapture/launch around it."""
        self._loop_cache_generation: int = -1
        self._enemy_loop_cache_key: int | None = None
        """Enemy-general tile_index the enemy loop cache was built against. The predicted
        general moves without a pathability recalc, so the enemy cache rebuilds when this
        key changes even if resets_total did not."""
        self.new_loop_analyses: typing.List[typing.Tuple[Tile, LoopScoreResult]] = []
        """Freshly-computed positive loop analyses from the latest re_scan (cache misses only).
        Drained by BotRendering.render_city_loop_analysis for the pink band / CD## debug render."""

        self.ensure_reachability_matrix_built()

    def __getstate__(self):
        state = self.__dict__.copy()
        for key in ("map", "_loop_detector", "_loop_analysis_cache", "_enemy_loop_analysis_cache", "new_loop_analyses"):
            if key in state:
                del state[key]
        return state

    def __setstate__(self, state):
        if "last_scan_turn" not in state:
            state["last_scan_turn"] = -1
        self.__dict__.update(state)
        self.map = None
        self._loop_detector = None
        self._loop_analysis_cache = {}
        self._enemy_loop_analysis_cache = {}
        self._loop_cache_generation = -1
        self._enemy_loop_cache_key = None
        self.new_loop_analyses = []

    def re_scan(self, board_analysis: BoardAnalyzer):
        self.last_scan_turn = self.map.turn
        self.city_scores: typing.Dict[Tile, CityScoreData] = {}
        self.player_city_scores: typing.Dict[Tile, CityScoreData] = {}
        self.enemy_city_scores: typing.Dict[Tile, CityScoreData] = {}
        self.undiscovered_mountain_scores: typing.Dict[Tile, CityScoreData] = {}
        self.owned_contested_cities: typing.Set[Tile] = set()
        self.enemy_contested_cities: typing.Set[Tile] = set()
        self.large_neutral_negatives: typing.Set[Tile] = set()
        self.cities_in_play: typing.Set[Tile] = set()
        self.new_loop_analyses: typing.List[typing.Tuple[Tile, LoopScoreResult]] = []

        if self.reachability_costs_matrix is None:
            self.ensure_reachability_matrix_built(force=True)

        # pathability generation check: distance_mapper.recalculate() fires from event handlers
        # (captures, discovered ownership flips) AND internally in map.update when pathable tile
        # counts change (swamps/modifiers) - resets_total catches all of them.
        curLoopGeneration = self.map.distance_mapper.resets_total
        if self._loop_cache_generation != curLoopGeneration:
            self._loop_analysis_cache.clear()
            self._enemy_loop_analysis_cache.clear()
            self._loop_cache_generation = curLoopGeneration

        allyDistMap = None
        teammate = None

        if self.map.is_2v2:
            teammate = self.map.players[[t for t in self.map.teammates][0]]
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_magician_army_into_nothing_when_it_clearly_moved_up_into_fog -
            # player.dead intentionally lags one turn behind a general capture (score-diff leftGame protocol in
            # map.update()), while players[].general is cleared immediately when the capture is processed. For that
            # one-turn window a 'living' teammate legitimately has general=None, so dead alone cannot guard this.
            if not teammate.dead and teammate.general is not None:
                allyDistMap = self.map.distance_mapper.get_tile_dist_matrix(teammate.general)

        # Loop-attack anchors: our general always (3x weighted in the detector), plus teammate
        # generals in 2v2, plus our owned cities (the detector reduces them to the frontier set).
        loopGenerals: typing.List[Tile] = [self.general]
        if self.map.is_2v2:
            for teammateIdx in self.map.teammates:
                teammatePlayer = self.map.players[teammateIdx]
                if not teammatePlayer.dead and teammatePlayer.general is not None:
                    loopGenerals.append(teammatePlayer.general)
        loopCities: typing.List[Tile] = list(self.map.players[self.general.player].cities)

        # Enemy-side loop anchor: the PREDICTED enemy general only
        # (intergeneral_analysis.tileB, 3x weighted inside the detector). Enemy-owned cities
        # are no longer anchors - after the BFS the 3 closest discovered enemy cities are
        # scored against just this general (how loop-abusable the city is for whoever holds
        # it, i.e. how well WE could dance a recapture/launch around it). The cache key is
        # the general's tile_index: it moves without a pathability recalc, so the enemy
        # cache rebuilds when the key changes even if resets_total did not.
        enemyLoopGen: Tile | None = None
        if board_analysis.intergeneral_analysis is not None:
            enemyLoopGen = board_analysis.intergeneral_analysis.tileB
            enemyLoopKey = enemyLoopGen.tile_index if enemyLoopGen is not None else None
            if self._enemy_loop_cache_key != enemyLoopKey:
                self._enemy_loop_analysis_cache.clear()
                self._enemy_loop_cache_key = enemyLoopKey

        expensiveCities = []
        numCities = [0]

        def foreachFunc(tile: Tile, dist: int):
            # TODO calculate predicted enemy city locations in fog and explore mountains more in places we would WANT cities to be
            # tileMightBeUndiscCity = not tile.discovered and tile.isObstacle and tile in self.map.reachable_tiles
            # if not (tile.isCity or tileMightBeUndiscCity):
            if tile.player == -1 and tile.army < 0 and (0 - tile.army) / (dist + 1) >= 4:
                self.large_neutral_negatives.add(tile)


            if tile.isMountain:
                return True

            if not tile.isCity:
                return False

            numCities[0] += 1

            score = CityScoreData(tile)
            isCostlyCity = tile.army > 5 or self.map.is_tile_enemy(tile)
            isNegCity = tile.army <= 0
            isFriendly = self.map.is_player_on_team_with(tile.player, board_analysis.general.player)

            if isCostlyCity and len(expensiveCities) < 30:
                expensiveCities.append(tile)
                self._calculate_nearby_city_scores(tile, board_analysis, score)
            else:
                if isNegCity:
                    score.neutral_city_nearby_score = 100 - tile.army
                    score.friendly_city_nearby_score = 50 - tile.army
                else:
                    score.neutral_city_nearby_score = 50000 / (1 + tile.army)
                    score.friendly_city_nearby_score = 20000 / (1 + tile.army)

            if tile.isNeutral:
                # Tests/test_CityAnalyzer.py::test_should_not_take_contested_neutral_city_on_enemy_frontline -
                # a neutral city on the far side of a mountain wall from our defensive posture gets
                # abused by enemy loop attacks (they recapture then threaten our general from behind
                # while our response walks the wrong side). The factor must land on the score BEFORE
                # _calculate_distance_scores so the ratio/differential/through-city values reflect it.
                loopResult = self._get_cached_loop_analysis(tile, loopGenerals, loopCities)
                score.loop_exploitability = loopResult.score
                score.loop_exploitability_factor = LoopDetector.compute_exploitability_factor(loopResult.score)

            self._calculate_distance_scores(tile, board_analysis, score)
            self._calculate_relevance_score(tile, board_analysis, score)

            if isCostlyCity and len(expensiveCities) < 30:
                self._calculate_danger_score(tile, board_analysis, score)
                self._calculate_expandability_score(tile, board_analysis, score)
            else:
                score.city_defensability_score = 20000.0 / numCities[0]
                score.city_expandability_score = 2000.0 / numCities[0]
                if isCostlyCity:
                    score.city_general_defense_score = 10.0 / numCities[0]
                else:
                    score.city_general_defense_score = 20.0 / numCities[0]

            if allyDistMap is not None:
                self._calculate_2v2_score(tile, board_analysis, allyDistMap, teammate, score)

            # if tile.isCity:
            if tile.isNeutral:
                if self.last_targeted_neut_city == tile:
                    score.city_relevance_score += 50
                    score.city_relevance_score *= 1.05

                self.city_scores[tile] = score
            elif isFriendly:
                self.player_city_scores[tile] = score
                if self.is_contested(tile):
                    self.owned_contested_cities.add(tile)
                # City is "in play" if it's not further from enemy general than our general is
                centralDefenseEnemyGeneralThreshold = board_analysis.intergeneral_analysis.bMap.raw[board_analysis.general.tile_index]
                isCityInPlay = score.distance_from_enemy_general <= centralDefenseEnemyGeneralThreshold
                logbook.info(
                    f'CENTRAL_DEFENSE_CITY_IN_PLAY_DECISION turn={self.map.turn} city={tile} player={tile.player} enemyDist={score.distance_from_enemy_general} generalEnemyDist={centralDefenseEnemyGeneralThreshold} playerDist={score.distance_from_player_general} inPlay={isCityInPlay}')
                if isCityInPlay:
                    self.cities_in_play.add(tile)
            else:
                self.enemy_city_scores[tile] = score
                if self.is_contested(tile):
                    self.enemy_contested_cities.add(tile)
            #
            # else:
            #     self.undiscovered_mountain_scores[tile] = score

        SearchUtils.breadth_first_foreach_dist(
            self.map,
            self.map.players[self.general.player].tiles,
            maxDepth=30,
            foreachFunc=foreachFunc,
            bypassDefaultSkip=True
        )

        # Enemy-city loop exploitability is now scoped to the predicted enemy general as
        # the sole anchor and limited to the 3 closest discovered enemy cities (by distance
        # from our general, then tile_index for determinism). distance_from_player_general
        # was filled in by _calculate_distance_scores during the BFS above. This feeds the
        # launch-plan enemy-city goal bonus in BotExpansionOps.get_launch_plan_options.
        if enemyLoopGen is not None:
            closestEnemyCities = sorted(
                (score for score in self.enemy_city_scores.values() if score.tile.discovered),
                key=lambda score: (score.distance_from_player_general, score.tile.tile_index))[:3]
            for score in closestEnemyCities:
                # Tests/test_CityAnalyzer.py: loop exploitability of this enemy city measured
                # against the PREDICTED enemy general only - how loop-abusable the city is
                # for whoever holds it. The factor is NOT applied to distance scoring like
                # the neutral-city one is; it is informational/launch-bonus data only.
                result = self._get_cached_enemy_loop_analysis(score.tile, enemyLoopGen)
                score.loop_exploitability = result.score
                score.loop_exploitability_factor = LoopDetector.compute_exploitability_factor(result.score)

        logbook.info(
            f'CENTRAL_DEFENSE_CITY_SCAN_SUMMARY turn={self.map.turn} playerCities={[str(city) for city in self.player_city_scores.keys()]} citiesInPlay={[str(city) for city in self.cities_in_play]}')

    def reset_reachability(self):
        self.reachability_costs_matrix = None
        self.reachable_from_matrix = None
        self._loop_analysis_cache.clear()
        self._enemy_loop_analysis_cache.clear()

    def _get_cached_loop_analysis(self, city: Tile, generals: typing.List[Tile], cities: typing.List[Tile]) -> LoopScoreResult:
        """
        Loop-attack exploitability for a neutral city, cached until reset_reachability (the same
        pathability-generation boundary the map's distance_mapper.recalculate events mark).
        """
        cached = self._loop_analysis_cache.get(city)
        if cached is not None:
            return cached
        if self._loop_detector is None:
            # deserialized analyzers (BotSerialization resume) drop the detector with the map;
            # rebuild lazily on first real scan
            self._loop_detector = LoopDetector(self.map)
        result = self._loop_detector.get_total_loop_exploitability_detail(city, generals, cities)
        self._loop_analysis_cache[city] = result
        if result.score > 0:
            self.new_loop_analyses.append((city, result))
        return result

    def _get_cached_enemy_loop_analysis(self, city: Tile, enemyGeneral: Tile) -> LoopScoreResult:
        """
        Loop-attack exploitability of an enemy-owned city measured against the PREDICTED
        enemy general only (3x weighted inside the detector) - how loop-abusable the city
        is for whoever holds it, i.e. how well we could dance a recapture/launch around it.
        Cached until the anchor key or the pathability generation changes - see re_scan.
        Only the 3 closest discovered enemy cities are analyzed per scan.
        """
        cached = self._enemy_loop_analysis_cache.get(city)
        if cached is not None:
            return cached
        if self._loop_detector is None:
            self._loop_detector = LoopDetector(self.map)
        result = self._loop_detector.get_total_loop_exploitability_detail(city, [enemyGeneral], [])
        self._enemy_loop_analysis_cache[city] = result
        if result.score > 0:
            self.new_loop_analyses.append((city, result))
        return result

    def get_enemy_city_loop_factor(self, city: Tile, expectedEnemyGeneral: Tile) -> float:
        """
        Loop-exploitability distance factor for an enemy city, valid only when the enemy
        loop cache was built against `expectedEnemyGeneral` as its sole anchor. Returns
        1.0 (no adjustment) when the cache key does not match or the city has no score in
        the latest scan.
        """
        if self._enemy_loop_cache_key != expectedEnemyGeneral.tile_index:
            return 1.0
        score = self.enemy_city_scores.get(city)
        if score is None:
            return 1.0
        return score.loop_exploitability_factor

    @staticmethod
    def get_neutral_city_ratio_weight(city_count: int) -> float:
        """
        Early neutral cities are disproportionately valuable, so their true proximity ratio gets a
        stronger exponent. player.cityCount includes the general: <=1 is the first neutral city,
        2 the second, 3 the third, and 4+ later cities.
        """
        if city_count <= 1:
            return 2.0
        if city_count == 2:
            return 1.5
        if city_count == 3:
            return 1.0
        return 0.8

    def ensure_reachability_matrix_built(self, force: bool = False):
        if self.reachability_costs_matrix is not None and not force:
            return
        if len(self.map.swamps) > 0 or self.map.is_walled_city_game:
            self.reachable_from_matrix, self.reachability_costs_matrix = SearchUtils.build_reachability_cost_map_matrix(self.map, [self.general])
        else:
            self.reachability_costs_matrix = MapMatrix(self.map, 0)
            self.reachable_from_matrix = MapMatrix(self.map, None)

    def _calculate_distance_scores(self, city: Tile, board_analysis: BoardAnalyzer, score: CityScoreData):
        """
        O(1)

        if the sum of the cities distance from both generals is equal to or greater than the shortest path
        between generals currently, then it does not decrease the path at all. If the sum is less than the shortest
        path lengh, then it decreases the path by that much.

        If the difference is negative, the amount negative indicates how 'out of the way' of the main path the city is.

        The score is then the amount it shortens the path multiplied by how much closer it is to us than the enemy.

        @param city:
        @param board_analysis:
        @return:
        """

        for adj in city.movable:
            if adj.isObstacle:
                continue
            score.distance_from_player_general = min(score.distance_from_player_general, board_analysis.intergeneral_analysis.aMap[adj] + 1)
            score.distance_from_enemy_general = min(score.distance_from_enemy_general, board_analysis.intergeneral_analysis.bMap[adj] + 1)

        currentShortest = board_analysis.intergeneral_analysis.shortestPathWay.distance

        score.intergeneral_distance_through_city = score.distance_from_enemy_general + score.distance_from_player_general

        score.intergeneral_distance_differential = currentShortest - score.intergeneral_distance_through_city

        score.raw_general_distances_ratio = score.distance_from_player_general / max(1, score.distance_from_enemy_general)

        # Tests/test_CityAnalyzer.py::test_loop_exploitability__factor_applies_to_city_distance_scoring -
        # true distances stay true for path/relevance math. Loop exploitability only inflates the
        # neutral-city target-selection ratio, so a loop-vulnerable city reads as effectively
        # closer to the enemy without corrupting the measured intergeneral geometry.
        if score.tile.isNeutral and score.loop_exploitability_factor != 1.0:
            score.general_distances_ratio = score.raw_general_distances_ratio * score.loop_exploitability_factor
        else:
            score.general_distances_ratio = score.raw_general_distances_ratio

        # Make this MUCH more impactful to the score, but cap it so we don't massively prioritize
        # cities behind us. The sqrt(0.1) floor preserves the exact legacy 0.1 floor at weight 1.0
        # while stronger early-city weights still distinguish safe close-city ratios.
        ratioWeight = self.get_neutral_city_ratio_weight(self.map.players[self.general.player].cityCount) if score.tile.isNeutral else 1.0
        cappedRawRatio = max(score.raw_general_distances_ratio, 0.31622776601683794)
        score.general_distances_ratio_squared_capped = cappedRawRatio ** (2.0 * ratioWeight)

    def _calculate_danger_score(self, tile: Tile, board_analysis: BoardAnalyzer, score: CityScoreData):
        """
        O(N) worst case

        @param tile:
        @param board_analysis:
        @param score:
        @return:
        """
        # used to prevent tiles right next to general from being weighted WAY better than tiles 2 tiles away etc
        if self.map.turn > 200 or not tile.isNeutral:
            scaleOffset = 10
        else:
            scaleOffset = max(0, tile.army - 34)

        score.city_general_defense_score = 0.2 + 1.0 / max(1, score.distance_from_player_general + scaleOffset) / max(0.2, score.raw_general_distances_ratio)

        tilesNearbyFriendlyCounter = Counter(3)
        tilesNearbyEnemyCounter = Counter(3)
        tilesNearbyEnemyEffectiveArmyCounter = Counter(0)
        def scoreNearbyTerritoryFunc(curTile: Tile, distance: int):
            if curTile.isNeutral or curTile.isObstacle:
                return

            if self.map.is_player_on_team_with(curTile.player, board_analysis.general.player):
                tilesNearbyFriendlyCounter.add(1)
            else:
                tilesNearbyEnemyCounter.add(1)
                tilesNearbyEnemyEffectiveArmyCounter.add(max(0, curTile.army - 1))

        maxDist = min(15, board_analysis.intergeneral_analysis.shortestPathWay.distance // 4)
        self.foreach_around_city(tile, board_analysis, maxDist, scoreNearbyTerritoryFunc)

        # Tests/test_CityContestation.py::CityContestationTests.test_should_capture_and_contest_city_3_17_when_winning:
        # ENEMY cities: raw enemy TILE count is a meaningless contest measure - 14 scattered
        # 1-army tiles cannot retake anything, while a consolidated hidden stack can. What
        # matters is the army the owner can actually bring against the city: effective army
        # already nearby (army-1 per tile, immediately available) plus their fog army
        # (standingArmy - visibleStandingArmy, an exact upper bound from the public scoreboard)
        # discounted by the walk distance from their predicted general to the city, since fog
        # army massed far away cannot arrive in time to contest. X3Xn0OPgU t88: green's ~7 fog
        # army sat on their general 9 tiles from the city while every nearby green tile was a
        # 1-army stub, so the city was indefensible for them - yet the tile-count denominator
        # scored defensability 0.34 and the trivially-capturable city was never even evaluated.
        # (Neutral cities keep the legacy tile-count denominator: their 'owner' has no army.)
        isEnemyCity = tile.player >= 0 and not self.map.is_player_on_team_with(tile.player, board_analysis.general.player)
        if isEnemyCity:
            ownerPlayerObj = self.map.players[tile.player]
            enemyFogArmy = max(0, ownerPlayerObj.standingArmy - ownerPlayerObj.visibleStandingArmy)
            enemyGenDist = max(1, score.distance_from_enemy_general)
            fogContestArmy = enemyFogArmy / max(1.0, enemyGenDist / 3.0)
            enemyDenominator = max(1.0, tilesNearbyEnemyEffectiveArmyCounter.value + fogContestArmy)
        else:
            enemyDenominator = tilesNearbyEnemyCounter.value

        score.city_defensability_score = (score.friendly_city_nearby_score + tilesNearbyFriendlyCounter.value // 2) / score.general_distances_ratio_squared_capped / enemyDenominator

        # Tests/test_CityAnalyzer.py::test_should_not_take_contested_neutral_city_on_enemy_frontline -
        # loop exploitability means the enemy can recapture and then attack around the wall while
        # our response is committed the wrong way. Weight that danger once here rather than
        # compounding it through distance, ratio, relevance, and defensability simultaneously.
        if tile.isNeutral and score.loop_exploitability_factor != 1.0:
            score.city_defensability_score /= score.loop_exploitability_factor

    def _calculate_nearby_city_scores(self, tile: Tile, board_analysis: BoardAnalyzer, score: CityScoreData):
        """
        O(N) to map size worst case
        @param tile:
        @param board_analysis:
        @param score:
        @return:
        """
        nearbyFriendlyCityScore = Counter(0)
        nearbyEnemyCityScore = Counter(0)
        nearbyNeutralCityScore = Counter(0)
        maxDist = min(15, board_analysis.intergeneral_analysis.shortestPathWay.distance // 3)
        frPlayer = board_analysis.general.player
        def scoreNearbyCitiesFunc(curTile: Tile, distance: int):
            if curTile == tile:
                return
            isFriendly = self.map.is_player_on_team_with(curTile.player, frPlayer)
            if curTile.isCity or curTile.isGeneral:
                if isFriendly:
                    nearbyFriendlyCityScore.value += (maxDist - distance)
                elif curTile.player == -1:
                    distMult = maxDist - distance
                    if curTile.army < 4:
                        nearbyNeutralCityScore.value += (distMult * ScaleUtils.rescale_value(min(curTile.army, -100), -100, 4, 40, 5))
                    elif curTile.army < 40:
                        nearbyNeutralCityScore.value += (distMult * ScaleUtils.rescale_value(curTile.army, 4, 40, 4, 1))
                    else:
                        nearbyNeutralCityScore.value += distMult
                else:
                    nearbyEnemyCityScore.value += (maxDist - distance)
            elif curTile.player >= 0:
                distMult = maxDist - distance
                if isFriendly:
                    nearbyFriendlyCityScore.value += 0.1 * distMult * (curTile.army - 1)
                else:
                    nearbyEnemyCityScore.value += 0.1 * distMult * (curTile.army - 1)

        self.foreach_around_city(tile, board_analysis, maxDist, scoreNearbyCitiesFunc)

        score.enemy_city_nearby_score = nearbyEnemyCityScore.value
        score.neutral_city_nearby_score = nearbyNeutralCityScore.value
        score.friendly_city_nearby_score = nearbyFriendlyCityScore.value

    def _calculate_relevance_score(self, tile: Tile, board_analysis: BoardAnalyzer, score: CityScoreData):
        """
        O(1)

        @param tile:
        @param board_analysis:
        @param score:
        @return:
        """
        score.neighboring_city_relevance = (2 * score.friendly_city_nearby_score + score.neutral_city_nearby_score) / (score.enemy_city_nearby_score + 2)

        # base offset keeps the very closest cities from being orders of magnitude higher score than 1-2 tiles away
        baseOffset = -5
        # +baseOffset - 15 for example, where +baseOffset is on the shortest path and 15 is way out of the way
        differentialNormalizedPositive = 0 - min(baseOffset, score.intergeneral_distance_differential + baseOffset)
        pathRelevance = score.neighboring_city_relevance / differentialNormalizedPositive
        playerProximityRelevance = max(0.0, 1.0 - score.raw_general_distances_ratio) * 0.35
        pathRelevance += playerProximityRelevance
        # logbook.warning(f'TODO REMOVE pathRelevance probably not working right, tile {tile} scored {pathRelevance:.3f} (from neighboring_city_relevance {score.neighboring_city_relevance:.3f} / differentialNormalizedPositive {differentialNormalizedPositive}; intergeneral_distance_differential {score.intergeneral_distance_differential})')
        if pathRelevance < 0:
            pathRelevance = 0

        score.city_relevance_score = pathRelevance

    def _calculate_expandability_score(self, tile: Tile, board_analysis: BoardAnalyzer, score: CityScoreData):
        """
        O(N) worst case

        @param tile:
        @param board_analysis:
        @param score:
        @return:
        """
        initExpValue = 40
        if tile.isNeutral:
            initExpValue = max(1, 60 - tile.army)
        expCounter = Counter(initExpValue)
        cityDist = score.distance_from_player_general
        # when the tiles were previously unreachable, or on the other side of a long wall, caps how much value they are worth
        cap = 8
        def scoreNearbyExpandabilityFunc(curTile: Tile, distance: int):
            if not curTile.isNeutral or curTile.isCity or curTile.isMountain:
                return

            tileNewDist = distance + cityDist
            oldDist = min(tileNewDist + cap, board_analysis.intergeneral_analysis.aMap[curTile])
            # if positive, we open this tile up, if negative ignore
            tileExplorabilityDifferential = oldDist - tileNewDist
            if tileExplorabilityDifferential >= 0:
                expCounter.add(tileExplorabilityDifferential)

            # and then just give points for nearby neutral tiles in general
            expCounter.add(0.4)

        maxDist = min(15, board_analysis.intergeneral_analysis.shortestPathWay.distance // 4)
        self.foreach_around_city(tile, board_analysis, maxDist, scoreNearbyExpandabilityFunc)

        score.city_expandability_score = expCounter.value

    def _calculate_2v2_score(
            self,
            tile: Tile,
            board_analysis: BoardAnalyzer,
            ally_dist_map: MapMatrixInterface[int],
            teammate: Player,
            score: CityScoreData):
        """
        O(1)

        @param tile:
        @param board_analysis:
        @param ally_dist_map:
        @param teammate:
        @param score:
        @return:
        """

        usDistFromCity = board_analysis.intergeneral_analysis.aMap[tile]
        allyDistFromUs = board_analysis.intergeneral_analysis.aMap[teammate.general]
        allyDistFromCity = ally_dist_map[tile]

        cityDistSum = usDistFromCity + allyDistFromCity
        if DebugHelper.IS_DEBUGGING:
            logbook.info(f'2v2 ally city calc, {str(tile)} - cityDistSum {cityDistSum} = usDistFromCity {usDistFromCity} + allyDistFromCity {allyDistFromCity}, vs allyDistFromUs {allyDistFromUs}')
        if cityDistSum < allyDistFromUs:
            oldExpScore = score.city_expandability_score
            oldRelScore = score.city_relevance_score
            score.city_expandability_score += 100
            score.city_relevance_score *= 2
            score.city_defensability_score *= 2
            score.city_general_defense_score *= 2
            if DebugHelper.IS_DEBUGGING:
                logbook.info(
                    f'2v2 CHOKE city, {str(tile)} - exp {oldExpScore} -> {score.city_expandability_score},  rel {oldRelScore} -> {score.city_relevance_score}')
        #
        # if allyDistFromCity < usDistFromCity:
        #     score.city_expandability_score += 0.05

    def foreach_around_city(self, tile: Tile, board_analysis: BoardAnalyzer, maxDist: int, foreachFunc: typing.Callable[[Tile, int], None]):
        def newForeach(t: Tile, dist: int) -> bool:
            foreachFunc(t, dist)
            return t.isObstacle and t != tile

        SearchUtils.breadth_first_foreach_dist(
            board_analysis.map,
            [tile],
            maxDist,
            newForeach,
            noLog=True,
            bypassDefaultSkip=True)

    def get_sorted_neutral_scores(self) -> typing.List[typing.Tuple[Tile, CityScoreData]]:
        tileScores = [t for t in sorted(self.city_scores.items(), reverse=True, key=lambda ts: ts[1].get_weighted_neutral_value(log=len(self.city_scores) < 20))]
        return tileScores

    def get_sorted_enemy_scores(self) -> typing.List[typing.Tuple[Tile, CityScoreData]]:
        enemyTileScores = [t for t in sorted(self.enemy_city_scores.items(), reverse=True, key=lambda ts: ts[1].get_weighted_enemy_capture_value(log=len(self.enemy_city_scores) < 20))]
        return enemyTileScores

    def is_contested(self, city: Tile, captureCutoffAgoTurns: int = 20, enemyTerritorySearchDepth: int = 4) -> bool:
        if self.win_condition_analyzer is not None and self.win_condition_analyzer.was_city_recently_contested(city, capture_cutoff_ago_turns=captureCutoffAgoTurns):
            return True

        if city.turn_captured > self.map.turn - captureCutoffAgoTurns:
            return True

        countFriendlyNear = SearchUtils.Counter(0)
        countEnemyNear = SearchUtils.Counter(0)

        def counterFunc(tile: Tile, dist: int):
            if self.map.is_player_on_team_with(tile.player, city.player):
                countFriendlyNear.add(1)
            elif tile.player >= 0:
                countEnemyNear.add(1)

        SearchUtils.breadth_first_foreach_dist_fast_no_neut_cities(
            self.map,
            [city],
            maxDepth=enemyTerritorySearchDepth,
            foreachFunc=counterFunc,
        )

        if countEnemyNear.value > countFriendlyNear.value:
            return True

        return False
