from unittest.mock import patch

from Army import Army
from ArmyTracker import ArmyTracker
from BoardAnalyzer import BoardAnalyzer
from Strategy.OpponentTracker import OpponentTracker
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile, TILE_OBSTACLE


class ArmyTrackerEmergenceDepthTests(TestBase):
    """
    Unit coverage for ArmyTracker.get_emergence_max_depth_to_general_or_none's
    default residual resolution.

    Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_double_fog_capture_emergence
    reproduces the live t156->t157 case at game scale: a fully explained fog
    capture leaves the destination tile with armyDelta -87 but
    unexplainedDelta 0. The standing-army general bound must key off the
    unexplained residual, not the raw delta, or explained captures keep
    eliminating the enemy's real general position.
    """
    __slots__ = ()

    @staticmethod
    def _explained_capture_tile() -> Tile:
        """A tile whose -87 army delta is fully explained (unexplainedDelta 0)."""
        tile = Tile(0, 0)
        tile.delta.armyDelta = -87
        tile.delta.unexplainedDelta = 0
        return tile

    def _load_small_map(self) -> tuple[MapBase, ArmyTracker]:
        """Loads a tiny 3-player map and returns it with a fresh ArmyTracker."""
        rawMap = """|  |  |
aG1f58gG1
a1 M
|  |  |
aTiles=2
fTiles=1
gTiles=1
"""
        map, _ = self.load_map_and_general_from_string(rawMap, turn=200, player_index=0)
        return map, ArmyTracker(map)

    def test_fog_source_only_infers_hidden_city_when_mobile_pool_is_short(self) -> None:
        """An adjacent hidden obstacle can explain a reveal only if city army is needed."""
        rawMap = """|   |   |   |   |   |   |
aG1 a1  O   b10 b3  bG1
a1  a1  a1  b1  b1  b1
|   |   |   |   |   |   |
aTiles=5
bTiles=6
"""
        for mobileFogArmy, expectedCity in ((9, False), (8, True)):
            with self.subTest(mobileFogArmy=mobileFogArmy):
                map, general = self.load_map_and_general_from_string(rawMap, turn=201, player_index=0)
                enemy = map.players[map.At(5, 0).player]
                enemy.cityCount = 2
                opponentTracker = OpponentTracker(map)
                opponentTracker.get_current_cycle_stats_by_player(enemy.index).approximate_fog_army_available_total = mobileFogArmy
                tracker = ArmyTracker(map, opponentTracker=opponentTracker)
                analysis = BoardAnalyzer(map, general)
                enemyGen = enemy.general if enemy.general is not None else map.At(5, 0)
                analysis.rebuild_intergeneral_analysis(enemyGen, possibleSpawns=None)
                tracker._boardAnalysis = analysis
                city = map.At(2, 0)
                emerged = map.At(3, 0)
                contradicted = map.At(4, 0)
                # 'O' loads as an observatory (mountain); the fallback under test needs a
                # genuine undiscovered obstacle, so put the cell into that state directly.
                city.tile = TILE_OBSTACLE
                city.isMountain = False
                city.isObservatory = False
                city.discovered = False
                city._recalc_derived()
                for neighbor in emerged.movable:
                    neighbor.visible = neighbor != city
                self.assertTrue(city.isUndiscoveredObstacle)

                tracker._place_unresolved_fog_source(enemy.index, emerged, 9, contradicted, contradicted)

                self.assertEqual(expectedCity, city.isCity)
                if expectedCity:
                    self.assertEqual(enemy.index, city.player)

    def test_fog_land_flood_only_crosses_newly_visible_trail(self) -> None:
        """Spent-fog flood crosses hidden own land but only fresh trail-1 visible tiles."""
        # The mountain keeps the far-side 1 out of the emergence's connected flood:
        # any own hidden land adjacent to the reveal is connected by definition, so a
        # recipient must sit behind impassable ground to stay a valid swap target.
        rawMap = """|   |   |   |   |   |   |
b5  b2  b10 M   b1  aG1
|   |   |   |   |   |   |
aTiles=1
bTiles=4
"""
        for turn, corridorArmy, gainedSight, canCross in (
            (205, 2, True, True), (206, 2, True, False), (205, 3, True, False),
            (205, 1, False, False), (206, 1, True, True),
        ):
            with self.subTest(turn=turn, corridorArmy=corridorArmy, gainedSight=gainedSight):
                map, _ = self.load_map_and_general_from_string(rawMap, turn=turn, player_index=0)
                tracker = ArmyTracker(map)
                donor, corridor, emerged, recipient = (map.At(x, 0) for x in (0, 1, 2, 4))
                # donor is speculative hidden fog land; recipient is a formerly-seen
                # fogged ordinary 1 on the far side of the emergence.
                donor.isTempFogPrediction = True
                donor.discovered = False
                donor.visible = False
                recipient.visible = False
                corridor.visible = True
                emerged.visible = True
                corridor.army = corridorArmy
                corridor.delta.gainedSight = gainedSight
                tracker._unresolved_fog_land_directions[emerged] = corridor
                initial = sorted((donor.army, recipient.army))

                tracker._redistribute_unresolved_fog_land(emerged.player)

                self.assertEqual(1 if canCross else 5, donor.army)
                self.assertEqual(initial, sorted((donor.army, recipient.army)))
                self.assertEqual(corridorArmy, corridor.army)

    def test_fog_source_rejects_newly_visible_non_one_corridor(self) -> None:
        """The only path to a known fog source needs a visible departure trail."""
        rawMap = """|   |   |   |   |
aG1 b26 b3  bG26
|   |   |   |   |
aTiles=1
bTiles=3
"""
        map, _ = self.load_map_and_general_from_string(rawMap, turn=201, player_index=0)
        tracker = ArmyTracker(map)
        emerged = map.At(1, 0)
        corridor = map.At(2, 0)
        source = map.At(3, 0)
        emerged.visible = True
        emerged.delta.gainedSight = True
        corridor.visible = True
        corridor.delta.gainedSight = True
        source.visible = False
        tracker.tiles_ever_owned_by_player[source.player].add(source)

        for turn, corridorArmy, canRoute in (
            (200, 2, True), (201, 1, True), (201, 2, True), (201, 3, False),
            (205, 2, True), (206, 2, False), (239, 1, True), (239, 2, False), (239, 3, False),
        ):
            with self.subTest(turn=turn, corridorArmy=corridorArmy):
                map.turn = turn
                corridor.army = corridorArmy
                path = tracker.find_fog_source(source.player, emerged, delta=25, depthLimit=2)
                if canRoute:
                    self.assertIsNotNone(path)
                    self.assertEqual([emerged, corridor, source], path.tileList)
                else:
                    self.assertIsNone(path)

    def test_default_residual_zero_returns_none_without_touching_map(self) -> None:
        """Default resolution must read unexplainedDelta; a fully explained
        capture has no emergence evidence, so the bound is None before any
        map/player state is consulted (a bare tracker proves the early return)."""
        tracker = object.__new__(ArmyTracker)
        tile = self._explained_capture_tile()

        self.assertIsNone(tracker.get_emergence_max_depth_to_general_or_none(5, tile))

    def test_default_residual_zero_skips_standing_army_bound_on_real_map(self) -> None:
        """Same scenario on a real map with tiny fog standing army: pre-fix the
        raw -87 delta exceeded the bound threshold and returned a distance;
        post-fix the unexplained residual 0 short-circuits to None and the
        standing-army calculator is never consulted."""
        map, tracker = self._load_small_map()
        player = map.players[5]
        player.standingArmy = 10
        player.visibleStandingArmy = 0
        tile = map.At(0, 1)
        tile.delta.armyDelta = -87
        tile.delta.unexplainedDelta = 0

        with patch.object(tracker, '_calculate_maximum_general_distance_for_raw_fog_standing_army', return_value=17) as calcMock:
            result = tracker.get_emergence_max_depth_to_general_or_none(5, tile, useOpponentKnownFogTileArmy=False)

        self.assertIsNone(result)
        calcMock.assert_not_called()

    def test_explicit_zero_returns_none(self) -> None:
        """An explicit 0 amount is not emergence evidence even when the raw
        delta is large."""
        map, tracker = self._load_small_map()
        player = map.players[5]
        player.standingArmy = 53
        player.visibleStandingArmy = 0
        tile = map.At(0, 1)
        tile.delta.armyDelta = -87
        tile.delta.unexplainedDelta = 0

        self.assertIsNone(
            tracker.get_emergence_max_depth_to_general_or_none(5, tile, 0, useOpponentKnownFogTileArmy=False))

    def test_explicit_positive_amount_still_uses_standing_army_heuristic(self) -> None:
        """Explicit emergence amounts bypass the residual default entirely:
        87 <= 2*53-4 produces no bound, while 110 > 102 invokes the raw
        standing-army distance calculation unchanged."""
        map, tracker = self._load_small_map()
        player = map.players[5]
        player.standingArmy = 53
        player.visibleStandingArmy = 0
        tile = map.At(0, 1)
        tile.delta.armyDelta = -87
        tile.delta.unexplainedDelta = 0

        self.assertIsNone(
            tracker.get_emergence_max_depth_to_general_or_none(5, tile, 87, useOpponentKnownFogTileArmy=False))

        with patch.object(tracker, '_calculate_maximum_general_distance_for_raw_fog_standing_army', return_value=17) as calcMock:
            result = tracker.get_emergence_max_depth_to_general_or_none(5, tile, 110, useOpponentKnownFogTileArmy=False)

        self.assertEqual(17, result)
        calcMock.assert_called_once_with(player, 53)

    def test_records_initial_expansion_once_at_first_real_city_transition(self) -> None:
        """The first cityCount 1->2 transition snapshots tile count and turn exactly once."""
        map, tracker = self._load_small_map()
        enemy = map.players[5]
        enemy.lastCityCount = 1
        enemy.cityCount = 2
        enemy.tileCount = 17
        map.turn = 133

        self.assertTrue(tracker._record_initial_expansion_tile_count(enemy))
        self.assertEqual(17, tracker.initial_expansion_tile_counts[5])
        self.assertEqual(133, tracker.initial_expansion_tile_count_turns[5])

        enemy.tileCount = 18
        map.turn = 134
        self.assertFalse(tracker._record_initial_expansion_tile_count(enemy))
        self.assertEqual(17, tracker.initial_expansion_tile_counts[5])
        self.assertEqual(133, tracker.initial_expansion_tile_count_turns[5])

    def test_does_not_record_initial_expansion_for_friendly_or_non_transition_player(self) -> None:
        """Friendly players and enemies outside the exact 1->2 transition are ignored."""
        map, tracker = self._load_small_map()
        friendly = map.players[0]
        friendly.lastCityCount = 1
        friendly.cityCount = 2
        friendly.tileCount = 20
        self.assertFalse(tracker._record_initial_expansion_tile_count(friendly))
        self.assertEqual(0, tracker.initial_expansion_tile_counts[0])

        enemy = map.players[5]
        enemy.lastCityCount = 2
        enemy.cityCount = 3
        enemy.tileCount = 30
        self.assertFalse(tracker._record_initial_expansion_tile_count(enemy))
        self.assertEqual(0, tracker.initial_expansion_tile_counts[5])

    def test_initial_expansion_neutral_evidence_only_counts_after_first_city_turn(self) -> None:
        """A pre-first-city neutral scouting cannot disprove later fog capture; a post-turn one can."""
        map, tracker = self._load_small_map()
        tracker.initial_expansion_tile_count_turns[5] = 100
        candidate = Tile(1, 1)
        candidate.discovered = True
        candidate.visible = False
        candidate.player = -1
        candidate.lastSeen = 99

        self.assertTrue(tracker._can_be_initial_expansion_land(5, candidate, set()))

        candidate.lastSeen = 100
        self.assertFalse(tracker._can_be_initial_expansion_land(5, candidate, set()))

    def test_initial_expansion_cities_are_leaf_budget_not_pass_through_land(self) -> None:
        """No city can be pre-city pass-through land, regardless of its current owner."""
        map, tracker = self._load_small_map()
        tracker.initial_expansion_tile_count_turns[5] = 100
        candidate = Tile(1, 1)
        candidate.isCity = True
        candidate.player = 5

        self.assertFalse(tracker._can_be_initial_expansion_land(5, candidate, {candidate}))

    def test_large_first_emergence_fog_includes_scouted_hidden_land(self) -> None:
        """Terrain discovery is not ownership certainty once a tile returns to fog."""
        map, tracker = self._load_small_map()
        candidate = Tile(1, 1)
        candidate.discovered = True
        candidate.discoveredAsNeutral = True
        candidate.visible = False
        candidate.player = -1

        self.assertTrue(tracker._can_traverse_large_first_emergence_fog(5, candidate, False))

        candidate.visible = True
        candidate.player = 0
        self.assertFalse(tracker._can_traverse_large_first_emergence_fog(5, candidate, False))

        candidate.player = 5
        self.assertTrue(tracker._can_traverse_large_first_emergence_fog(5, candidate, False))


class First25SpawnEliminationTests(TestBase):
    """Small-state coverage for turn-50 spawn elimination from first-25 expansion evidence."""
    __slots__ = ()

    def _build_ffa_start_map(self, player_count: int = 4) -> tuple[MapBase, Tile]:
        """Build a tiny FFA map whose (0,0) spawn candidate has only one liberty."""
        width = 8
        height = 8
        grid = [[Tile(x, y, tileIndex=y * width + x) for x in range(width)] for y in range(height)]
        grid[1][0].isMountain = True
        grid[1][0]._recalc_derived()

        generalCoords = [(7, 7), (0, 0), (7, 0), (0, 7)]
        for playerIdx, (x, y) in enumerate(generalCoords[:player_count]):
            tile = grid[y][x]
            tile.player = playerIdx
            tile.isGeneral = True
            tile.army = 1
            tile._recalc_derived()

        map = self.get_test_map(grid, turn=50, player_index=0, num_players=player_count)
        for tile in map.get_all_tiles():
            tile.visible = False
            tile.discovered = False
            tile._recalc_derived()
        for playerIdx in range(1, player_count):
            map.generals[playerIdx] = None
            map.players[playerIdx].general = None
        return map, map.At(7, 7)

    def test_ffa_turn50_start_limits_all_enemies_and_counts_annihilated_army(self) -> None:
        """FFA enemies all get the turn-50 start bound; paired combat losses repair missing land count."""
        map, _ = self._build_ffa_start_map()
        tracker = ArmyTracker(map)
        tileCounts = [25, 25, 20, 25]
        for playerIdx, tileCount in enumerate(tileCounts):
            player = map.players[playerIdx]
            player.tileCount = tileCount
            player.cityCount = 1
            player.score = 51 if tileCount == 25 else 45

        # Pre-fix this value is neither tracked nor consumed: p2's 20 visible tiles must become
        # effectively 25 once five army were annihilated in player combat during the first 25.
        tracker.first25_annihilated_army_by_player[2] = 5

        tracker.perf_timer.begin_move(50)
        tracker.scan_movement_and_emergences(None, 50, None)

        oneLibertySpawn = map.At(0, 0)
        for enemyIdx in (1, 2, 3):
            self.assertFalse(
                tracker.valid_general_positions_by_player[enemyIdx][oneLibertySpawn],
                f'p{enemyIdx} should eliminate the one-liberty spawn at turn 50')

    def test_first25_paired_combat_losses_are_counted_once_for_both_players(self) -> None:
        """Equal negative army deltas on two opposing players are player-combat evidence, once per turn."""
        map, _ = self._build_ffa_start_map()
        tracker = ArmyTracker(map)
        map.turn = 10
        for playerIdx in (1, 2):
            map.players[playerIdx].expectedScoreDelta = 1
            map.players[playerIdx].actualScoreDelta = -2
        map.players[3].expectedScoreDelta = 1
        map.players[3].actualScoreDelta = 1

        tracker._record_first25_player_combat_losses()
        tracker._record_first25_player_combat_losses()

        self.assertEqual([0, 3, 3, 0], tracker.first25_annihilated_army_by_player)

    def test_first25_unpaired_army_loss_is_not_counted_as_player_combat(self) -> None:
        """A one-sided loss can be neutral-city spend, not proof of a player army collision."""
        map, _ = self._build_ffa_start_map()
        tracker = ArmyTracker(map)
        map.turn = 10
        map.players[1].expectedScoreDelta = 1
        map.players[1].actualScoreDelta = -2
        map.players[2].expectedScoreDelta = 1
        map.players[2].actualScoreDelta = 1
        map.players[3].expectedScoreDelta = 1
        map.players[3].actualScoreDelta = 1

        tracker._record_first25_player_combat_losses()

        self.assertEqual([0, 0, 0, 0], tracker.first25_annihilated_army_by_player)


class ArmyTrackerFogDiscountTests(TestBase):
    """Unit coverage for ArmyTracker.get_recently_tracked_fog_army_amount.

    The QK fog-risk discount must count each linked fog-split component once
    (aliases share entangledArmies links) while genuinely independent stacks -
    even same-named ones - each contribute their own estimate. Only hidden
    armies concretely seen within max_age turns are eligible.
    """
    __slots__ = ()

    def _load_map(self) -> MapBase:
        rawMap = """|  |  |
aG1f58gG1
a1 M
|  |  |
aTiles=2
fTiles=1
gTiles=1
"""
        map, _ = self.load_map_and_general_from_string(rawMap, turn=200, player_index=0)
        map.turn = 200
        return map

    @staticmethod
    def _fog_army(tracker: ArmyTracker, tile: Tile, player: int, value: int, last_seen: int,
                  entangled_value: int | None = None) -> Army:
        tile.visible = False
        army = Army(tile)
        army.player = player
        army.value = value
        army.entangledValue = entangled_value
        army.last_seen_turn = last_seen
        tracker.armies[tile] = army
        return army

    @staticmethod
    def _fresh_tiles(map: MapBase, count: int) -> list[Tile]:
        return sorted(map.tiles_by_index, key=lambda t: t.tile_index)[:count]

    def test_discount_counts_recent_hidden_armies_up_to_max_age(self) -> None:
        """Age 1 and boundary age 5 count; stale age 6 and never-seen do not."""
        map = self._load_map()
        tracker = ArmyTracker(map)
        tiles = self._fresh_tiles(map, 4)
        self._fog_army(tracker, tiles[0], 5, 10, 199)   # age 1
        self._fog_army(tracker, tiles[1], 5, 20, 195)   # age 5 boundary
        self._fog_army(tracker, tiles[2], 5, 30, 194)   # age 6 stale
        self._fog_army(tracker, tiles[3], 5, 40, 0)     # never concretely seen

        self.assertEqual(30, tracker.get_recently_tracked_fog_army_amount(5))

    def test_discount_counts_transitive_alias_component_once(self) -> None:
        """A-B-C entanglement is one component: only the largest member counts."""
        map = self._load_map()
        tracker = ArmyTracker(map)
        tiles = self._fresh_tiles(map, 3)
        a = self._fog_army(tracker, tiles[0], 5, 10, 199)
        b = self._fog_army(tracker, tiles[1], 5, 25, 198)
        c = self._fog_army(tracker, tiles[2], 5, 15, 196)
        a.entangledArmies.append(b)
        b.entangledArmies.extend([a, c])
        c.entangledArmies.append(b)

        self.assertEqual(25, tracker.get_recently_tracked_fog_army_amount(5))

    def test_discount_same_name_unlinked_armies_count_separately(self) -> None:
        """Independent stacks sharing a wrapped letter name are not aliases."""
        map = self._load_map()
        tracker = ArmyTracker(map)
        tiles = self._fresh_tiles(map, 2)
        first = self._fog_army(tracker, tiles[0], 5, 7, 199)
        second = self._fog_army(tracker, tiles[1], 5, 9, 198)
        first.name = 'Q'
        second.name = 'Q'

        self.assertEqual(16, tracker.get_recently_tracked_fog_army_amount(5))

    def test_discount_ignores_wrong_player_visible_and_scrapped(self) -> None:
        """Only the queried player's hidden live recently-seen armies count."""
        map = self._load_map()
        tracker = ArmyTracker(map)
        tiles = self._fresh_tiles(map, 5)
        self._fog_army(tracker, tiles[0], 5, 10, 199)              # counts
        self._fog_army(tracker, tiles[1], 6, 50, 199)              # wrong player
        visible = self._fog_army(tracker, tiles[2], 5, 20, 199)    # tile visible
        visible.tile.visible = True
        scrapped = self._fog_army(tracker, tiles[3], 5, 30, 199)   # scrapped
        scrapped.scrapped = True
        self._fog_army(tracker, tiles[4], 5, 40, 199, entangled_value=4)  # entangledValue wins

        # tiles[4] adds its entangledValue 4, not its raw value 40.
        self.assertEqual(14, tracker.get_recently_tracked_fog_army_amount(5))

    def test_discount_sums_components_and_empty_tracker_returns_zero(self) -> None:
        """Two unlinked components each contribute; no armies -> 0."""
        map = self._load_map()
        tracker = ArmyTracker(map)
        self.assertEqual(0, tracker.get_recently_tracked_fog_army_amount(5))
        tiles = self._fresh_tiles(map, 2)
        self._fog_army(tracker, tiles[0], 5, 6, 199)
        self._fog_army(tracker, tiles[1], 5, 8, 198)

        self.assertEqual(14, tracker.get_recently_tracked_fog_army_amount(5))


class ArmyTrackerFogPoolDepletionTests(TestBase):
    """Fast unit coverage for retiring tracked fog armies when the enemy mobile fog pool is spent."""
    __slots__ = ()

    def test_large_emergence_with_depleted_pool_drops_all_fog_armies(self) -> None:
        rawMap = """|  |  |  |  |  |
aG1a1 b10b9 bG1
a1 b7 b5 b20b1 
|  |  |  |  |  |
aTiles=3
bTiles=7
"""
        map, _ = self.load_map_and_general_from_string(rawMap, turn=201, player_index=0)
        enemy = map.players[map.At(4, 0).player]
        for player in map.players:
            player.tiles = [t for t in map.get_all_tiles() if t.player == player.index]
            player.tileCount = len(player.tiles)
            player.score = sum(t.army for t in player.tiles)

        opponentTracker = OpponentTracker(map)
        opponentTracker.get_current_cycle_stats_by_player(enemy.index).approximate_fog_army_available_total = 2
        tracker = ArmyTracker(map, opponentTracker=opponentTracker)

        firstFogTile = map.At(2, 0)
        secondFogTile = map.At(3, 0)
        independentFogTile = map.At(2, 1)
        visibleTile = map.At(3, 1)
        for tile in (firstFogTile, secondFogTile, independentFogTile):
            tile.visible = False
        visibleTile.visible = True

        firstFogArmy = Army(firstFogTile)
        firstFogArmy.player = enemy.index
        firstFogArmy.value = 9
        firstFogArmy.last_seen_turn = 196
        secondFogArmy = Army(secondFogTile)
        secondFogArmy.player = enemy.index
        secondFogArmy.value = 8
        secondFogArmy.last_seen_turn = 196
        firstFogArmy.entangledArmies.append(secondFogArmy)
        secondFogArmy.entangledArmies.append(firstFogArmy)
        independentFogArmy = Army(independentFogTile)
        independentFogArmy.player = enemy.index
        independentFogArmy.value = 4
        independentFogArmy.last_seen_turn = 196
        visibleArmy = Army(visibleTile)
        visibleArmy.player = enemy.index
        visibleArmy.value = 19
        visibleArmy.last_seen_turn = map.turn
        tracker.armies[firstFogTile] = firstFogArmy
        tracker.armies[secondFogTile] = secondFogArmy
        tracker.armies[independentFogTile] = independentFogArmy
        tracker.armies[visibleTile] = visibleArmy
        tracker._fog_emergence_players_this_turn.add(enemy.index)

        tracker.verify_player_tile_and_army_counts_valid()

        self.assertNotIn(firstFogTile, tracker.armies)
        self.assertNotIn(secondFogTile, tracker.armies)
        self.assertNotIn(independentFogTile, tracker.armies)
        self.assertEqual(1, firstFogTile.army)
        self.assertEqual(1, secondFogTile.army)
        self.assertEqual(1, independentFogTile.army)
        self.assertIs(visibleArmy, tracker.armies[visibleTile])
        self.assertFalse(visibleArmy.scrapped)
        self.assertEqual(20, visibleTile.army)
