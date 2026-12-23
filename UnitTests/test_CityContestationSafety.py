"""Unit tests for Strategy/CityContestationSafety.py speculative-city helpers.

Regression: Tests/test_CityGather.py
CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
"""
import typing

import SearchUtils
from BotModules.BotCityOps import BotCityOps
from BotModules.BotDefense import BotDefense
from Sim.GameSimulator import GameSimulatorHost
from Strategy.CityContestationSafety import (
    PREDICTED_CITY_ARMY_RESERVE,
    get_predicted_city_army_reserve,
    get_safe_predicted_city_approaches,
    is_speculative_predicted_city,
)
from Tests.TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


def _mark_speculative(city: Tile) -> Tile:
    """Mark a city tile as an undiscovered isTempFogPrediction city in-place."""
    city.isTempFogPrediction = True
    city.discovered = False
    city.visible = False
    return city


class CityContestationSafetyTests(TestBase):
    """Tests for speculative predicted-city reserve and safe-approach helpers."""

    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    def _load(self, mapData: str) -> typing.Tuple[MapBase, Tile, Tile]:
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 100, fill_out_tiles=False)
        return map, general, enemyGeneral

    def test_reserve__known_enemy_city_gets_zero(self):
        mapData = """
|    |    |    |    |
aG20 a1   bC3  bG20
|    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = map.At(2, 0)
        self.assertTrue(city.isCity)
        self.assertEqual(0, get_predicted_city_army_reserve(city))
        self.assertFalse(is_speculative_predicted_city(city))

    def test_reserve__discovered_fog_city_gets_zero(self):
        mapData = """
|    |    |    |    |
aG20 a1   bC3  bG20
|    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = map.At(2, 0)
        city.isTempFogPrediction = True
        city.discovered = True
        self.assertEqual(0, get_predicted_city_army_reserve(city))
        self.assertFalse(is_speculative_predicted_city(city))

    def test_reserve__speculative_enemy_city_gets_reserve(self):
        mapData = """
|    |    |    |    |
aG20 a1   bC3  bG20
|    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = _mark_speculative(map.At(2, 0))
        self.assertEqual(PREDICTED_CITY_ARMY_RESERVE, get_predicted_city_army_reserve(city))
        self.assertTrue(is_speculative_predicted_city(city))

    def test_reserve__neutral_city_and_general_get_zero(self):
        mapData = """
|    |    |    |    |
aG20 a1   C4   bG20
|    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        neutralCity = _mark_speculative(map.At(2, 0))
        self.assertEqual(0, get_predicted_city_army_reserve(neutralCity))
        self.assertFalse(is_speculative_predicted_city(neutralCity))
        self.assertFalse(is_speculative_predicted_city(map.At(0, 0)))
        self.assertEqual(0, get_predicted_city_army_reserve(map.At(0, 0)))

    def test_safe_approaches__cave_side_denied_enemy_side_allowed(self):
        # City at (5,1). Approach (4,1) is a mountain-walled pocket whose BFS
        # finds no alternate enemy targets within 3 steps (cave side) and must
        # be denied; the enemy-land side approaches must stay safe.
        mapData = """
|    |    |    |    |    |    |    |    |    |
aG20 a1   a1   a1   a1   a1   a1   a1   b1
M    M    M    M    a1   bC3  b1   b1   b1
M    M    M    M    M    b1   b1   b1   b1
M    M    M    M    a1   a1   a1   a1   bG20
a1   a1   a1   a1   a1   a1   a1   a1   a1
|    |    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = _mark_speculative(map.At(5, 1))
        safe = get_safe_predicted_city_approaches(map, city)
        self.assertNotIn(map.At(4, 1), safe)
        self.assertIn(map.At(6, 1), safe)
        self.assertIn(map.At(5, 2), safe)
        self.assertIn(map.At(5, 0), safe)

    def test_safe_approaches__non_speculative_returns_all_pathable(self):
        mapData = """
|    |    |    |    |
aG20 a1   bC3  bG20
|    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = map.At(2, 0)
        safe = get_safe_predicted_city_approaches(map, city)
        neighbors = {t for t in city.movable if not t.isObstacle and not t.isNotPathable}
        self.assertEqual(neighbors, safe)

    def test_safe_approaches__known_city_not_denied(self):
        # Same cave topology as above but the city is discovered/known: every
        # pathable approach must be returned.
        mapData = """
|    |    |    |    |    |    |    |    |    |
aG20 a1   a1   a1   a1   a1   a1   a1   b1
M    M    M    M    a1   bC3  b1   b1   b1
M    M    M    M    M    b1   b1   b1   b1
M    M    M    M    a1   a1   a1   a1   bG20
a1   a1   a1   a1   a1   a1   a1   a1   a1
|    |    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = map.At(5, 1)
        city.isTempFogPrediction = True
        city.discovered = True
        safe = get_safe_predicted_city_approaches(map, city)
        neighbors = {t for t in city.movable if not t.isObstacle and not t.isNotPathable}
        self.assertEqual(neighbors, safe)
        self.assertIn(map.At(4, 1), safe)

    def test_safe_approaches__targets_beyond_city_do_not_count(self):
        # Approach (2,0) sits on the friendly side; the only enemy land is on
        # the far side of the city itself plus a mountain wall, so BFS can
        # never reach 3 alternate targets and the approach is denied. The
        # enemy-side approach (4,0) stays safe.
        mapData = """
|    |    |    |    |    |    |    |    |
aG20 a1   a1   bC3  b1   b1   b1   b1
M    M    M    M    b1   b1   b1   bG20
a1   a1   a1   a1   a1   a1   a1   a1
|    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = _mark_speculative(map.At(3, 0))
        safe = get_safe_predicted_city_approaches(map, city)
        self.assertNotIn(map.At(2, 0), safe)
        self.assertIn(map.At(4, 0), safe)

    def test_safe_approaches__targets_beyond_speculative_bridge_do_not_count(self):
        # Approach (3,0) is unobserved enemy land adjacent to the speculative
        # city at (2,0). The only corridor to the >=3 enemy targets beyond it
        # passes through a SECOND undiscovered predicted city at (4,0), which
        # BFS may not traverse - so the approach is denied. Control: with
        # (4,0) as ordinary enemy land the corridor opens and the same
        # approach is safe, isolating the bridge effect. (3,0) is marked
        # undiscovered since observed enemy land at the approach is itself
        # proof of reachability under the wall-break rule.
        mapDataSpec = """
|    |    |    |    |    |    |    |    |
aG20 a1   bC3  b1   bC3  b1   b1   b1
a1   a1   a1   a1   a1   a1   a1   bG20
|    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapDataSpec)
        city = _mark_speculative(map.At(2, 0))
        _mark_speculative(map.At(4, 0))
        approach = map.At(3, 0)
        approach.discovered = False
        approach.visible = False
        safe = get_safe_predicted_city_approaches(map, city)
        self.assertNotIn(approach, safe)
        self.assertEqual(0, len(safe))

        mapDataLand = """
|    |    |    |    |    |    |    |    |
aG20 a1   bC3  b1   b1   b1   b1   b1
a1   a1   a1   a1   a1   a1   a1   bG20
|    |    |    |    |    |    |    |
        """
        map2, general2, enemyGeneral2 = self._load(mapDataLand)
        city2 = _mark_speculative(map2.At(2, 0))
        safe2 = get_safe_predicted_city_approaches(map2, city2)
        self.assertIn(map2.At(3, 0), safe2)

    def test_safe_approaches__observed_enemy_land_proves_wall_break_approach(self):
        # Approach (2,0) is unobserved fog with too few alternate targets,
        # but discovered enemy land (2,1) sits inside its connected region.
        # Observed enemy land on this side of the wall is proof of a real
        # wall break (or real land connection), so the approach is safe.
        mapData = """
|    |    |    |    |    |    |    |    |
aG20 a1   b1   bC3  b1   b1   b1   b1
a1   a1   b1   a1   a1   a1   a1   bG20
|    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = _mark_speculative(map.At(3, 0))
        approach = map.At(2, 0)
        approach.discovered = False
        approach.visible = False
        safe = get_safe_predicted_city_approaches(map, city)
        self.assertIn(approach, safe)

    def test_safe_approaches__enemy_land_beyond_our_land_does_not_prove(self):
        # Enemy land at (8,0) is reachable from the our-side approach (4,1)
        # only through our own territory - border adjacency, not breach
        # proof - so the approach is still denied.
        mapData = """
|    |    |    |    |    |    |    |    |    |
aG20 a1   a1   a1   a1   a1   a1   a1   b1
M    M    M    M    a1   bC3  b1   b1   b1
M    M    M    M    M    b1   b1   b1   b1
M    M    M    M    a1   a1   a1   a1   bG20
a1   a1   a1   a1   a1   a1   a1   a1   a1
|    |    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = _mark_speculative(map.At(5, 1))
        safe = get_safe_predicted_city_approaches(map, city)
        self.assertNotIn(map.At(4, 1), safe)

    def test_safe_approaches__distant_enemy_outside_depth_does_not_count(self):
        # The only enemy land is a single b1 tile far outside BFS depth 3 of
        # every approach, so all approaches are denied.
        mapData = """
|    |    |    |    |    |    |    |    |    |
aG20 a1   a1   a1   bC3  a1   a1   a1   a1   a1
a1   a1   a1   a1   a1   a1   a1   a1   bG20
a1   a1   a1   a1   a1   a1   a1   a1   b1
|    |    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self._load(mapData)
        city = _mark_speculative(map.At(4, 0))
        safe = get_safe_predicted_city_approaches(map, city)
        self.assertEqual(0, len(safe))


def _build_small_map(rows: list) -> str:
    """Format rows of cell strings into a loadable map string.

    Rows are lists of 5-char-padded cell strings; None rows become empty
    border rows. The first and last row must be None (borders).
    """
    width = max(len(r) for r in rows if r is not None)
    lines = []
    for row in rows:
        if row is None:
            lines.append(''.join('|    ' for _ in range(width)) + '|')
            continue
        lines.append(''.join(c.ljust(5) for c in row))
    return '\n' + '\n'.join(lines) + '\n'


# Small-map geometry shared by the routing tests: enemy city bC3 at (0,2),
# friendly stack at (2,0). Manhattan distance 4 either way:
#  - enemy route (2,0)->(1,0)->(0,0)->(0,1)->(0,2) captures three enemy b1s
#  - friendly route (2,0)->(2,1)->(1,1)->(1,2)->(0,2) crosses friendly tiles
def _routing_rows(friendly_army: int, stack_army: int, defender_army: int) -> list:
    fa = f'a{friendly_army}'
    return [
        None,
        ['b1', 'b1', f'a{stack_army}', 'a1'],
        ['b1', fa, fa, 'a1'],
        ['bC3', fa, 'a1', 'a1'],
        [f'b{defender_army}', 'a1', 'a1', 'aG5'],
        ['a1', 'a1', 'a1', 'bG20'],
        None,
    ]


class PreferCaptureSearchTests(TestBase):
    """Direct dest_breadth_first_target preferCapture tier tests.

    Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
    """

    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    def _load_routing_map(self, friendly_army: int = 1, stack_army: int = 25, defender_army: int = 10) -> typing.Tuple[MapBase, Tile, Tile]:
        mapData = _build_small_map(_routing_rows(friendly_army, stack_army, defender_army))
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 100, fill_out_tiles=False)
        return map, general, enemyGeneral

    def _search(self, map: MapBase, city: Tile, targetArmy: float, preferCapture: bool, player: int, skipTiles=None):
        return SearchUtils.dest_breadth_first_target(
            map, [city], targetArmy, 0.1, 6, None,
            preferCapture=preferCapture, searchingPlayer=player, skipTiles=skipTiles, noLog=True)

    def test_prefer_capture__prefers_enemy_tiles_over_friendly_one_tiles(self):
        map, general, enemyGeneral = self._load_routing_map()
        city = map.GetTile(0, 2)
        for targetArmy in (1.5, 8.0):
            path = self._search(map, city, targetArmy, True, general.player)
            self.assertIsNotNone(path)
            intermediate = path.tileList[1:-1]
            enemyTiles = [t for t in intermediate if t.player == enemyGeneral.player]
            self.assertEqual(len(intermediate), len(enemyTiles),
                             f'preferCapture must route over enemy tiles, got {[(t.x, t.y, t.player, t.army) for t in path.tileList]}')

    def test_prefer_capture_false__takes_friendly_one_route(self):
        # Control: without preferCapture the same search walks the friendly 1s.
        map, general, enemyGeneral = self._load_routing_map()
        city = map.GetTile(0, 2)
        path = self._search(map, city, 8.0, False, general.player)
        self.assertIsNotNone(path)
        weakFriendly = [t for t in path.tileList[1:-1]
                        if map.is_tile_on_team_with(t, general.player) and t.army < 3]
        self.assertGreater(len(weakFriendly), 0,
                           f'control search must cross friendly 1s, got {[(t.x, t.y) for t in path.tileList]}')

    def test_prefer_capture__prefers_friendly_three_plus_over_enemy_tiles(self):
        # Friendly 3+ tiles share the best capture tier with enemy captures,
        # and higher nextArmy breaks the tie in favor of gathering them.
        map, general, enemyGeneral = self._load_routing_map(friendly_army=3)
        city = map.GetTile(0, 2)
        path = self._search(map, city, 8.0, True, general.player)
        self.assertIsNotNone(path)
        intermediate = path.tileList[1:-1]
        friendlyThreePlus = [t for t in intermediate
                             if map.is_tile_on_team_with(t, general.player) and t.army >= 3]
        self.assertEqual(len(intermediate), len(friendlyThreePlus),
                         f'preferCapture must gather friendly 3+ tiles, got {[(t.x, t.y, t.player, t.army) for t in path.tileList]}')

    def test_prefer_capture__skip_tiles_refuses_friendly_one_paths(self):
        # With friendly <=1 tiles skipped, the same search that would walk the
        # friendly 1s must take the enemy route instead.
        map, general, enemyGeneral = self._load_routing_map()
        city = map.GetTile(0, 2)
        skip = {t for t in map.players[general.player].tiles if t.army <= 1}
        path = self._search(map, city, 8.0, True, general.player, skipTiles=skip)
        self.assertIsNotNone(path)
        intermediate = path.tileList[1:-1]
        enemyTiles = [t for t in intermediate if t.player == enemyGeneral.player]
        self.assertEqual(len(intermediate), len(enemyTiles),
                         f'skipTiles search must route over enemy tiles, got {[(t.x, t.y, t.player, t.army) for t in path.tileList]}')

    def test_prefer_capture__skip_tiles_returns_none_when_enemy_route_lacks_army(self):
        # When the enemy route cannot meet the army requirement and the only
        # other route crosses skipped friendly 1s, the search must return None
        # rather than a friendly-1 path.
        map, general, enemyGeneral = self._load_routing_map()
        city = map.GetTile(0, 2)
        skip = {t for t in map.players[general.player].tiles if t.army <= 1}
        path = self._search(map, city, 15.0, True, general.player, skipTiles=skip)
        self.assertIsNone(path)


class CityQuickKillRoutingTests(TestBase):
    """Quick-kill routing tests for undiscovered predicted cities and known cities.

    Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
    Loads the exact turn-195 fixture (or small routing maps) and calls the
    production entry points directly without running any sim turns.
    """

    FIXTURE = 'GameContinuationEntries/should_prefer_capturing_enemy_tiles_when_contesting_predicted_city___dXSTI1De9---1--195.txtmap'
    TRUE_FIXTURE = 'GameContinuationEntries/should_prefer_capturing_enemy_tiles_when_contesting_predicted_city___dXSTI1De9---1--195.truemap.txtmap'

    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    def _load_t195_bot(self, stack_army: int, temp_fog_prediction: bool):
        """Initialize a bot on the exact live turn-195 state, no sim turns.

        Mirrors the regression test: (10,13) is forced to neutral territory
        because in live t195 the fog-mountain-to-predicted-city flip happened
        without a territory rescan.
        """
        map, general, enemyGeneral = self.load_map_and_generals(self.TRUE_FIXTURE, 195, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(self.FIXTURE, respect_undiscovered=True, turn=195)
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = simHost.bot_hosts[general.player].eklipz_bot
        playerMap = simHost.get_player_map(general.player)
        bot.territories.territoryMap[playerMap.At(10, 13)] = -1
        bot.cityAnalyzer.re_scan(bot.board_analysis)
        bot._map.GetTile(14, 16).army = stack_army
        if not temp_fog_prediction:
            bot._map.GetTile(10, 13).isTempFogPrediction = False
        return bot

    def _count_weak_friendly_crossings(self, bot, path) -> int:
        return sum(1 for t in path.tileList[1:-1]
                   if bot._map.is_tile_on_team_with(t, bot.general.player) and t.army < 3)

    def test_quick_kill__undiscovered_tempfog_city_returns_none_when_only_friendly_one_route_viable(self):
        # Exact live turn 195: 35 army meets deepKillArmy 21 only via the
        # backwards friendly-1 route. The plan must be None, never that route.
        bot = self._load_t195_bot(stack_army=35, temp_fog_prediction=True)
        city = bot._map.GetTile(10, 13)
        self.assertTrue(city.isTempFogPrediction)
        self.assertFalse(city.discovered)
        plan = BotCityOps.get_quick_kill_on_enemy_cities_plan_option(bot, set())
        self.assertIsNone(plan)

    def test_quick_kill__undiscovered_tempfog_city_returns_enemy_route_with_enough_army(self):
        # With 50 army the enemy-capture route meets the reserve-adjusted
        # requirement, and it must cross zero friendly 1 tiles.
        bot = self._load_t195_bot(stack_army=50, temp_fog_prediction=True)
        plan = BotCityOps.get_quick_kill_on_enemy_cities_plan_option(bot, set())
        self.assertIsNotNone(plan)
        self.assertEqual(0, self._count_weak_friendly_crossings(bot, plan),
                         f'quick kill must not cross friendly 1s: {[(t.x, t.y, t.player, t.army) for t in plan.tileList]}')
        enemyTiles = [t for t in plan.tileList[1:-1] if not bot._map.is_tile_on_team_with(t, bot.general.player)]
        self.assertGreater(len(enemyTiles), 0, 'quick kill must capture enemy tiles en route')
        self.assertEqual((10, 13), (plan.tileList[-1].x, plan.tileList[-1].y))

    def test_quick_kill__undiscovered_nontempfog_city_never_returns_friendly_one_route(self):
        # Same requirements with isTempFogPrediction cleared (ownership stamped
        # after the prediction flag was lost): undiscovered predicted cities
        # still never route over friendly 1s.
        bot = self._load_t195_bot(stack_army=35, temp_fog_prediction=False)
        city = bot._map.GetTile(10, 13)
        self.assertFalse(city.isTempFogPrediction)
        self.assertFalse(city.discovered)
        plan = BotCityOps.get_quick_kill_on_enemy_cities_plan_option(bot, set())
        if plan is not None:
            self.assertEqual(0, self._count_weak_friendly_crossings(bot, plan),
                             f'quick kill must not cross friendly 1s: {[(t.x, t.y, t.player, t.army) for t in plan.tileList]}')

    def test_quick_kill__undiscovered_nontempfog_low_army_returns_no_friendly_one_route(self):
        # With too little army for the enemy-capture route, the non-tempfog
        # undiscovered city still must not produce a friendly-1 route.
        bot = self._load_t195_bot(stack_army=20, temp_fog_prediction=False)
        plan = BotCityOps.get_quick_kill_on_enemy_cities_plan_option(bot, set())
        if plan is not None:
            self.assertEqual(0, self._count_weak_friendly_crossings(bot, plan),
                             f'quick kill must not cross friendly 1s: {[(t.x, t.y, t.player, t.army) for t in plan.tileList]}')

    def _load_routing_bot(self, friendly_army: int = 1, stack_army: int = 25, defender_army: int = 10):
        mapData = _build_small_map(_routing_rows(friendly_army, stack_army, defender_army))
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 100, fill_out_tiles=False)
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, allAfkExceptMapPlayer=True)
        bot = simHost.bot_hosts[general.player].eklipz_bot
        return bot, bot._map.GetTile(0, 2)

    def _friendly_one_kill_path(self, bot, city: Tile):
        """The high-army preferCapture=False kill path crossing friendly 1s."""
        return SearchUtils.dest_breadth_first_target(
            bot._map, [city], 12, 0.1, 6, None,
            preferCapture=False, searchingPlayer=bot.general.player, noLog=True)

    def test_reroute__known_city_reroutes_over_enemy_tiles(self):
        # Requirement B: known enemy city, not a massive hold, original path
        # crossing friendly 1/2 tiles -> reroutes over enemy captures.
        bot, city = self._load_routing_bot()
        self.assertTrue(city.discovered)
        killPath = self._friendly_one_kill_path(bot, city)
        self.assertIsNotNone(killPath)
        self.assertTrue(BotCityOps._path_crosses_weak_friendly_tiles(bot, killPath))
        bestDef = BotDefense.get_best_defense(bot, city, killPath.length - 1, killPath.tileList)
        self.assertFalse(BotCityOps._is_massive_city_hold(bot, city, killPath, bestDef))
        rerouted = BotCityOps._try_reroute_city_kill_for_captures(bot, city, killPath, bestDef, negativeTiles=None, additionalIncrement=0)
        self.assertIsNot(killPath, rerouted)
        self.assertFalse(BotCityOps._path_crosses_weak_friendly_tiles(bot, rerouted),
                         f'reroute must not cross weak friendly tiles: {[(t.x, t.y, t.player, t.army) for t in rerouted.tileList]}')
        enemyTiles = [t for t in rerouted.tileList[1:-1] if not bot._map.is_tile_on_team_with(t, bot.general.player)]
        self.assertGreater(len(enemyTiles), 0, 'reroute must capture enemy tiles en route')
        self.assertEqual((killPath.start.tile.x, killPath.start.tile.y), (rerouted.start.tile.x, rerouted.start.tile.y))

    def test_reroute__keeps_friendly_three_plus_route(self):
        # Requirement B: a route over friendly 3+ tiles is gathering, not
        # backwards-walking, and must be kept.
        bot, city = self._load_routing_bot(friendly_army=3)
        killPath = self._friendly_one_kill_path(bot, city)
        self.assertIsNotNone(killPath)
        self.assertFalse(BotCityOps._path_crosses_weak_friendly_tiles(bot, killPath))
        friendlyThreePlus = [t for t in killPath.tileList[1:-1]
                             if bot._map.is_tile_on_team_with(t, bot.general.player) and t.army >= 3]
        self.assertGreater(len(friendlyThreePlus), 0)
        bestDef = BotDefense.get_best_defense(bot, city, killPath.length - 1, killPath.tileList)
        rerouted = BotCityOps._try_reroute_city_kill_for_captures(bot, city, killPath, bestDef, negativeTiles=None, additionalIncrement=0)
        self.assertIs(killPath, rerouted)

    def test_reroute__massive_hold_keeps_original_route(self):
        # Requirement B: a guaranteed massive hold keeps its route even when it
        # crosses friendly 1 tiles.
        bot, city = self._load_routing_bot(stack_army=80, defender_army=2)
        killPath = self._friendly_one_kill_path(bot, city)
        self.assertIsNotNone(killPath)
        self.assertTrue(BotCityOps._path_crosses_weak_friendly_tiles(bot, killPath))
        bestDef = BotDefense.get_best_defense(bot, city, killPath.length - 1, killPath.tileList)
        self.assertTrue(BotCityOps._is_massive_city_hold(bot, city, killPath, bestDef))
        rerouted = BotCityOps._try_reroute_city_kill_for_captures(bot, city, killPath, bestDef, negativeTiles=None, additionalIncrement=0)
        self.assertIs(killPath, rerouted)

