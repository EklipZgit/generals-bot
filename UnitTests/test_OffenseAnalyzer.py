from __future__ import annotations

import typing
import unittest
from dataclasses import dataclass

from TestBase import TestBase
from Army import Army
from ArmyTracker import ArmyTracker
from Behavior.OffenseAnalyzer import OffenseAnalyzer
from BoardAnalyzer import BoardAnalyzer
from Path import Path
from PerformanceTimer import PerformanceTimer
from Strategy.OpponentTracker import OpponentTracker
from ViewInfo import ViewInfo
from base.client.map import MapBase, Tile


class FakeOpponentTracker(OpponentTracker):
    """
    Test-only OpponentTracker that returns fixed fog-risk and historical emergence data.
    """
    def __init__(self, map: MapBase, fog_risk: int = 100, last_attacked: typing.List[typing.Tuple[int, Tile] | None] | None = None):
        super().__init__(map, None)
        self.fog_risk = fog_risk
        self.last_attacked = last_attacked or []

    def get_immediate_fog_risk(self, player: int, our_city_spanning_tree_tile_count: int) -> typing.Tuple[int, int, int, int]:
        return self.fog_risk, 50, 50, 0

    def get_last_attacked_from_locations(self, forPlayer: int, lastNRounds: int = 1) -> typing.List[typing.Tuple[int, Tile] | None]:
        return self.last_attacked


@dataclass(slots=True)
class FakeBot:
    targetPlayer: int
    targetPlayerExpectedGeneralLocation: Tile | None
    viewInfo: ViewInfo
    friendly_city_spanning_tree: typing.Set[Tile] | None


class OffenseAnalyzerSectionAUnitTests(TestBase):
    """
    Unit tests for OffenseAnalyzer Section A: anticipated enemy fog armies and aggregate distance matrix.
    """

    def test_should_select_close_well_separated_fog_sources_and_aggregate_distances(self):
        raw_map = (
            "|    |    |    |    |    |\n"
            "aG1  \n"
            "     \n"
            "     \n"
            "     \n"
            "bG1  \n"
            "|    |    |    |    |    |\n"
            "turn=1\n"
            "player_index=0\n"
            "bot_target_player=1\n"
            "targetPlayerExpectedGeneralLocation=4,4\n"
        )
        map, general, _ = self.load_map_and_generals_from_string(raw_map, turn=1, player_index=0, fill_out_tiles=False)

        # Force the enemy general to the far corner (4,4) so the core play area is large
        # and the bG1 tile at (0,4) can be used as a regular fog candidate.
        enemy_general = map.At(4, 4)
        enemy_general.player = 1
        enemy_general.isGeneral = True
        enemy_general.army = 1
        enemy_general.visible = True
        enemy_general.discovered = True
        map.generals[1] = enemy_general
        map.players[1].general = enemy_general

        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(enemy_general)

        army_tracker = ArmyTracker(map, PerformanceTimer(), None)

        # two high-emergence fog tiles in the core play area, separated by >= 5 tiles.
        # Both are outside the initial 3x3 vision so they remain undiscovered.
        t1 = map.At(4, 0)
        t2 = map.At(0, 4)
        for t in (t1, t2):
            t.isTempFogPrediction = True
            t.player = 1
            t.army = 1
            t.visible = False
            t.discovered = False
            t.isGeneral = False
            army_tracker.valid_general_positions_by_player[1].add(t)
            army_tracker.emergenceLocationMap[1].raw[t.tile_index] = 10.0

        # a third nearby candidate that should be excluded by the 5-tile separation rule
        t3 = map.At(4, 1)
        t3.isTempFogPrediction = True
        t3.player = 1
        t3.army = 1
        t3.visible = False
        t3.discovered = False
        t3.isGeneral = False
        army_tracker.valid_general_positions_by_player[1].add(t3)
        army_tracker.emergenceLocationMap[1].raw[t3.tile_index] = 10.0

        # tracked fog army on t1 so we can verify subtraction
        fog_army = Army(t1)
        fog_army.value = 7
        fog_army.player = 1
        fog_army.visible = False
        army_tracker.armies[t1] = fog_army

        opponent_tracker = FakeOpponentTracker(map, fog_risk=100)
        timer = PerformanceTimer()
        timer.begin_move('test')
        analyzer = OffenseAnalyzer(map, board, army_tracker, opponent_tracker, timer)

        bot = FakeBot(
            targetPlayer=1,
            targetPlayerExpectedGeneralLocation=enemy_general,
            viewInfo=ViewInfo(2, map),
            friendly_city_spanning_tree=set(),
        )

        analyzer.get_offense_options(bot, 0)

        # t1 and t2 are selected; t3 is too close to t1
        self.assertIn(t1, analyzer.anticipated_fog_armies)
        self.assertIn(t2, analyzer.anticipated_fog_armies)
        self.assertNotIn(t3, analyzer.anticipated_fog_armies)

        expected_t1 = max(0.0, 100 - map.distance_mapper.get_distance_between(t1, enemy_general) - 7)
        expected_t2 = max(0.0, 100 - map.distance_mapper.get_distance_between(t2, enemy_general))
        self.assertEqual(analyzer.anticipated_fog_armies[t1].anticipated_army_value, expected_t1)
        self.assertEqual(analyzer.anticipated_fog_armies[t2].anticipated_army_value, expected_t2)

        # the visible enemy general is also included as a concrete source
        self.assertIn(enemy_general, analyzer.anticipated_fog_armies)

        self.assertIsNotNone(analyzer.all_en_armies_distance_matrix)
        self.assertEqual(analyzer.all_en_armies_distance_matrix.raw[t1.tile_index], 0)
        self.assertEqual(analyzer.all_en_armies_distance_matrix.raw[t2.tile_index], 0)
        self.assertEqual(analyzer.all_en_armies_distance_matrix.raw[enemy_general.tile_index], 0)
        # general is 4 steps from the nearest selected fog source
        self.assertEqual(analyzer.all_en_armies_distance_matrix.raw[general.tile_index], 4)

    def test_should_return_empty_options_when_no_target_player(self):
        raw_map = (
            "|    |    |    |    |    |\n"
            "aG1  \n"
            "     \n"
            "     \n"
            "     \n"
            "bG1  \n"
            "|    |    |    |    |    |\n"
            "turn=1\n"
            "player_index=0\n"
        )
        map, general, enemy_general = self.load_map_and_generals_from_string(raw_map, turn=1, player_index=0, fill_out_tiles=False)

        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(enemy_general)

        army_tracker = ArmyTracker(map, PerformanceTimer(), None)
        opponent_tracker = FakeOpponentTracker(map)
        timer = PerformanceTimer()
        timer.begin_move('test')
        analyzer = OffenseAnalyzer(map, board, army_tracker, opponent_tracker, timer)

        bot = FakeBot(
            targetPlayer=-1,
            targetPlayerExpectedGeneralLocation=None,
            viewInfo=ViewInfo(2, map),
            friendly_city_spanning_tree=set(),
        )

        options = analyzer.get_offense_options(bot, 0)
        self.assertEqual(options, [])
        self.assertEqual(analyzer.anticipated_fog_armies, {})
        self.assertIsNone(analyzer.all_en_armies_distance_matrix)


class OffenseAnalyzerSectionBUnitTests(TestBase):
    """
    Unit tests for OffenseAnalyzer Section B: pivot distance maps and reverse threat matrix.
    """

    def test_should_build_pivot_distances_and_reverse_threat_matrix(self):
        raw_map = (
            "|    |    |    |    |    |\n"
            "aG1  \n"
            "     \n"
            "     \n"
            "                    bC1  \n"
            "                    bG1  \n"
            "|    |    |    |    |    |\n"
            "turn=1\n"
            "player_index=0\n"
            "bot_target_player=1\n"
        )
        map, general, enemy_general = self.load_map_and_generals_from_string(raw_map, turn=1, player_index=0, fill_out_tiles=False)

        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(enemy_general)

        army_tracker = ArmyTracker(map, PerformanceTimer(), None)
        opponent_tracker = FakeOpponentTracker(map)
        timer = PerformanceTimer()
        timer.begin_move('test')
        analyzer = OffenseAnalyzer(map, board, army_tracker, opponent_tracker, timer)

        bot = FakeBot(
            targetPlayer=1,
            targetPlayerExpectedGeneralLocation=enemy_general,
            viewInfo=ViewInfo(2, map),
            friendly_city_spanning_tree=set(),
        )

        analyzer.get_offense_options(bot, 0)

        # enemy_general is the general at (4,4) and bC1 at (4,3) is a city
        enemy_city = map.At(4, 3)
        self.assertTrue(enemy_city.isCity)
        self.assertEqual(enemy_city.player, 1)

        self.assertIn(enemy_general, analyzer.pivot_distances_by_tile_map)
        self.assertIn(enemy_city, analyzer.pivot_distances_by_tile_map)

        general_pivot = analyzer.pivot_distances_by_tile_map[enemy_general]
        city_pivot = analyzer.pivot_distances_by_tile_map[enemy_city]

        # base reverse threat is army + capture cost
        self.assertEqual(general_pivot.army_needed_to_maintain_threat.raw[enemy_general.tile_index], 2.0)
        self.assertEqual(city_pivot.army_needed_to_maintain_threat.raw[enemy_city.tile_index], 2.0)

        # tile (3,4) is adjacent to the general; its threat requirement should be
        # base + target tile army + 1 move + 1 production on turn 1 depth 1
        adjacent = map.At(3, 4)
        self.assertEqual(general_pivot.army_needed_to_maintain_threat.raw[adjacent.tile_index], 5.0)

        # aggregate distance matrix is the min across both pivots
        self.assertIsNotNone(analyzer.all_pivots_distance_matrix)
        self.assertEqual(analyzer.all_pivots_distance_matrix.raw[enemy_general.tile_index], 0)
        self.assertEqual(analyzer.all_pivots_distance_matrix.raw[enemy_city.tile_index], 0)
        self.assertEqual(analyzer.all_pivots_distance_matrix.raw[general.tile_index], 7)


class OffenseAnalyzerSectionCUnitTests(TestBase):
    """
    Unit tests for OffenseAnalyzer Section C: friendly large-army routing near enemy pivots.
    """

    def test_should_route_friendly_large_army_to_enemy_pivot(self):
        raw_map = (
            "|    |    |    |    |    |\n"
            "aG1  \n"
            "     \n"
            "     \n"
            "                    bC1  \n"
            "               a10  bG1  \n"
            "|    |    |    |    |    |\n"
            "turn=1\n"
            "player_index=0\n"
            "bot_target_player=1\n"
        )
        map, general, enemy_general = self.load_map_and_generals_from_string(raw_map, turn=1, player_index=0, fill_out_tiles=False)

        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(enemy_general)

        army_tracker = ArmyTracker(map, PerformanceTimer(), None)
        opponent_tracker = FakeOpponentTracker(map)
        timer = PerformanceTimer()
        timer.begin_move('test')
        analyzer = OffenseAnalyzer(map, board, army_tracker, opponent_tracker, timer)

        bot = FakeBot(
            targetPlayer=1,
            targetPlayerExpectedGeneralLocation=enemy_general,
            viewInfo=ViewInfo(2, map),
            friendly_city_spanning_tree=set(),
        )

        analyzer.get_offense_options(bot, 0)

        friendly_source = map.At(3, 4)
        self.assertEqual(friendly_source.player, 0)
        self.assertEqual(friendly_source.army, 10)

        self.assertIn(friendly_source, analyzer.friendly_army_dist_data)
        data = analyzer.friendly_army_dist_data[friendly_source]

        # moving from (3,4) with 10 army leaves 9 movable
        self.assertEqual(data.distance_matrix.raw[friendly_source.tile_index], 0)
        self.assertEqual(data.enemy_capture_count_matrix.raw[friendly_source.tile_index], 0)
        self.assertEqual(data.army_remaining_matrix.raw[friendly_source.tile_index], 9)

        # adjacent enemy general at (4,4): distance 1, 1 enemy captured, 9 - (1 + 1) = 7 remaining
        enemy_general = map.At(4, 4)
        self.assertEqual(data.distance_matrix.raw[enemy_general.tile_index], 1)
        self.assertEqual(data.enemy_capture_count_matrix.raw[enemy_general.tile_index], 1)
        self.assertEqual(data.army_remaining_matrix.raw[enemy_general.tile_index], 7)

        # enemy city at (4,3): two moves, 2 enemy tiles captured, 7 - (1 + 1) = 5 remaining
        enemy_city = map.At(4, 3)
        self.assertEqual(data.distance_matrix.raw[enemy_city.tile_index], 2)
        self.assertEqual(data.enemy_capture_count_matrix.raw[enemy_city.tile_index], 2)
        self.assertEqual(data.army_remaining_matrix.raw[enemy_city.tile_index], 5)

        # the friendly general at (0,0) is closer to itself than to any pivot, so it is excluded
        self.assertNotIn(general, analyzer.friendly_army_dist_data)


class OffenseAnalyzerSectionDUnitTests(TestBase):
    """
    Unit tests for OffenseAnalyzer Section D: collective offensive space search.
    """

    def test_should_compute_collective_offensive_space_and_mark_equal_distance_boundary(self):
        raw_map = (
            "|    |    |    |    |    |\n"
            "aG1                    \n"
            "                          \n"
            "                          \n"
            "bG3                 a10  \n"
            "|    |    |    |    |    |\n"
            "turn=1\n"
            "player_index=0\n"
            "bot_target_player=1\n"
        )
        map, general, enemy_general = self.load_map_and_generals_from_string(raw_map, turn=1, player_index=0, fill_out_tiles=False)

        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(enemy_general)

        army_tracker = ArmyTracker(map, PerformanceTimer(), None)
        opponent_tracker = FakeOpponentTracker(map)
        timer = PerformanceTimer()
        timer.begin_move('test')
        analyzer = OffenseAnalyzer(map, board, army_tracker, opponent_tracker, timer)

        bot = FakeBot(
            targetPlayer=1,
            targetPlayerExpectedGeneralLocation=enemy_general,
            viewInfo=ViewInfo(2, map),
            friendly_city_spanning_tree=set(),
        )

        analyzer.get_offense_options(bot, 0)

        friendly_source = map.At(4, 3)
        self.assertEqual(friendly_source.player, 0)
        self.assertEqual(friendly_source.army, 10)

        # (4,3) is the friendly large army; (0,3) is the enemy general.
        self.assertEqual(analyzer.offensive_tile_team_matrix.raw[friendly_source.tile_index], 0)
        self.assertEqual(analyzer.offensive_tile_army_source_matrix.raw[friendly_source.tile_index], friendly_source.tile_index)
        self.assertEqual(analyzer.offensive_tile_distance_matrix.raw[friendly_source.tile_index], 0)

        self.assertEqual(analyzer.offensive_tile_team_matrix.raw[enemy_general.tile_index], 1)
        self.assertEqual(analyzer.offensive_tile_army_source_matrix.raw[enemy_general.tile_index], enemy_general.tile_index)
        self.assertEqual(analyzer.offensive_tile_distance_matrix.raw[enemy_general.tile_index], 0)

        # (3,3) is one step from the friendly source and is not contested by the enemy.
        friendly_side_tile = map.At(3, 3)
        self.assertEqual(analyzer.offensive_tile_team_matrix.raw[friendly_side_tile.tile_index], 0)
        self.assertEqual(analyzer.offensive_tile_army_source_matrix.raw[friendly_side_tile.tile_index], friendly_source.tile_index)
        self.assertEqual(analyzer.offensive_tile_distance_matrix.raw[friendly_side_tile.tile_index], 1)
        self.assertEqual(analyzer.offensive_num_neutral_traversed_matrix.raw[friendly_side_tile.tile_index], 1)

        # (1,3) is one step from the enemy source.
        target_side_tile = map.At(1, 3)
        self.assertEqual(analyzer.offensive_tile_team_matrix.raw[target_side_tile.tile_index], 1)
        self.assertEqual(analyzer.offensive_tile_army_source_matrix.raw[target_side_tile.tile_index], enemy_general.tile_index)
        self.assertEqual(analyzer.offensive_tile_distance_matrix.raw[target_side_tile.tile_index], 1)
        self.assertEqual(analyzer.offensive_num_neutral_traversed_matrix.raw[target_side_tile.tile_index], 1)

        # (2,3) is equidistant from both seeds and should be marked as a tied boundary.
        boundary_tile = map.At(2, 3)
        self.assertEqual(analyzer.offensive_tile_distance_matrix.raw[boundary_tile.tile_index], 2)
        self.assertEqual(analyzer.offensive_tile_team_matrix.raw[boundary_tile.tile_index], -1)
        self.assertIsNone(analyzer.offensive_tile_army_source_matrix.raw[boundary_tile.tile_index])
        self.assertEqual(analyzer.offensive_num_neutral_traversed_matrix.raw[boundary_tile.tile_index], 2)

    def _analyze_turn_188_frontier(self, advance_friendly_army: bool) -> tuple[MapBase, Tile, OffenseAnalyzer]:
        """Restore the replay board and optionally apply only the known capture."""
        fixture = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.txtmap'
        map, general = self.load_map_and_general(fixture, 188, respect_undiscovered=True)
        if advance_friendly_army:
            source, dest = map.At(5, 11), map.At(6, 11)
            # Apply the capture directly; the opponent holds at (4,12).
            map.update_turn(189)
            map.update_visible_tile(dest.x, dest.y, general.player, source.army - 1 - dest.army)
            map.update_visible_tile(source.x, source.y, general.player, 1)
            map.update(bypassDeltas=True)

        target_player = int(map.resume_data['bot_target_player'])
        x, y = map.resume_data['targetPlayerExpectedGeneralLocation'].split(',')
        predicted_general = map.At(int(x), int(y))
        map.generals[target_player] = predicted_general
        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(predicted_general)

        timer = PerformanceTimer()
        timer.begin_move('test')
        tracker = ArmyTracker(map, timer, None)
        enemy_army = map.At(4, 12)
        enemy_army_obj = Army(enemy_army)
        # The txtmap preserves the stack's last-known army, not live visibility.
        enemy_army_obj.value = enemy_army.army - 1
        tracker.armies[enemy_army] = enemy_army_obj
        valid_positions = tracker.valid_general_positions_by_player[target_player]
        emergences = tracker.emergenceLocationMap[target_player]
        for tile, valid, emergence in zip(
                map.tiles_by_index, map.resume_data['bValidGeneralPos'], map.resume_data['bEmergences'].split(','), strict=True):
            if valid == '1':
                valid_positions.add(tile)
                emergences[tile] = float(emergence)
        analyzer = OffenseAnalyzer(map, board, tracker, FakeOpponentTracker(map), timer)
        analyzer.get_offense_options(FakeBot(target_player, predicted_general, ViewInfo(2, map), None), 0)
        return map, general, analyzer

    def test_turn_188_frontier_contests_same_tile_arrivals(self) -> None:
        """Mark simultaneous arrivals and the threatened stack at the replay frontier."""
        map, general, analyzer = self._analyze_turn_188_frontier(advance_friendly_army=False)
        ownership = analyzer.offensive_tile_team_matrix
        assert ownership is not None
        for tile, expected_team in (
                (map.At(8, 11), analyzer.friendly_team_id),
                (map.At(7, 14), -1),
                (map.At(5, 12), -1),
                (map.At(4, 12), -1),
                (map.At(2, 14), analyzer.target_team_id),
                (map.At(4, 16), analyzer.target_team_id),
                (general, analyzer.friendly_team_id),
        ):
            with self.subTest(tile=tile):
                self.assertEqual(ownership[tile], expected_team)

    def test_turn_188_frontier_contests_adjacent_arrivals(self) -> None:
        """After (5,11)->(6,11), mark both sides of the one-tile frontier."""
        map, general, analyzer = self._analyze_turn_188_frontier(advance_friendly_army=True)
        ownership = analyzer.offensive_tile_team_matrix
        assert ownership is not None
        for tile, expected_team in (
                (map.At(5, 12), -1),
                (map.At(6, 12), -1),
                (map.At(8, 13), analyzer.friendly_team_id),
                (map.At(8, 14), -1),
                (map.At(7, 14), -1),
                (general, analyzer.friendly_team_id),
                (map.At(2, 14), analyzer.target_team_id),
                (map.At(4, 16), analyzer.target_team_id),
        ):
            with self.subTest(tile=tile):
                self.assertEqual(ownership[tile], expected_team)


class OffenseAnalyzerSectionEUnitTests(TestBase):
    """
    Unit tests for OffenseAnalyzer Section E: stage-one actionable interception paths.
    """

    def test_should_emit_stage_one_interception_path_to_first_contested_boundary(self) -> None:
        """Stage-one routes terminate on contact without stepping into enemy space."""
        raw_map = (
            "|    |    |    |    |    |\n"
            "aG1                    \n"
            "                          \n"
            "                          \n"
            "bG1                 a10  \n"
            "|    |    |    |    |    |\n"
            "turn=1\n"
            "player_index=0\n"
            "bot_target_player=1\n"
        )
        map, general, enemy_general = self.load_map_and_generals_from_string(raw_map, turn=1, player_index=0, fill_out_tiles=False)

        board = BoardAnalyzer(map, general, None)
        board.rebuild_intergeneral_analysis(enemy_general)

        army_tracker = ArmyTracker(map, PerformanceTimer(), None)
        opponent_tracker = FakeOpponentTracker(map)
        timer = PerformanceTimer()
        timer.begin_move('test')
        analyzer = OffenseAnalyzer(map, board, army_tracker, opponent_tracker, timer)

        bot = FakeBot(
            targetPlayer=1,
            targetPlayerExpectedGeneralLocation=enemy_general,
            viewInfo=ViewInfo(2, map),
            friendly_city_spanning_tree=set(),
        )

        options = analyzer.get_offense_options(bot, 0)

        ownership = analyzer.offensive_tile_team_matrix
        assert ownership is not None
        self.assertTrue(options)
        for option in options:
            tiles = option.path.tileList
            self.assertGreaterEqual(len(tiles), 2)
            self.assertTrue(all(ownership[tile] == analyzer.friendly_team_id for tile in tiles[1:-1]))
            self.assertNotEqual(ownership[tiles[-1]], analyzer.friendly_team_id)

        shortest = min(options, key=lambda option: option.path.length)
        self.assertEqual(shortest.path.tileList, [map.At(4, 3), map.At(3, 3), map.At(2, 3)])
        self.assertEqual(ownership[map.At(2, 3)], -1)
        self.assertEqual(shortest.target_pivot_tile, enemy_general)
        self.assertEqual(shortest.path.value, 7.0)
        self.assertEqual(shortest.econValue, 3.0)
        self.assertEqual(shortest.damage_prevented, 1.0)
        self.assertEqual(shortest.raw_capture_econ_value, 2.0)


class OffenseAnalyzerEvasionUnitTests(TestBase):
    """
    Unit tests for OffenseAnalyzer isolated evasion analysis (no sim turns).
    """
    __slots__ = ()

    EVASION_MAP = (
        "|" + "    |" * 8 + "\n"
        "a20  " + "     " * 7 + "b20\n"
        "\n"
        "          aG1  " + "     " * 5 + "bG1\n"
        "\n"
        "a20  " + "     " * 7 + "b20\n"
        "|" + "    |" * 8 + "\n"
        "turn=1\n"
        "player_index=0\n"
        "bot_target_player=1\n"
    )

    # 7x5 scout board: a20 source at (0,0), a friendly a1 corridor
    # (0,0)->(1,0)->(2,0)->(3,0)->(4,0)->(4,1)->(4,2), our general aG1 at (0,4),
    # enemy general bG1 at (6,4). Candidate general hypotheses at (5,1)/(5,3)
    # are made hidden by the test's explicit visibility flags, not by fog state;
    # (4,0) sees only (5,1), (4,2) sees both.
    SCOUT_MAP = (
        "|" + "    |" * 6 + "\n" +
        "a20  " + "a1   " * 4 + "     " * 2 + "\n" +
        "     " * 4 + "a1   " + "     " * 2 + "\n" +
        "     " * 4 + "a1   " + "     " * 2 + "\n" +
        "     " * 7 + "\n" +
        "aG1  " + "     " * 5 + "bG1  " + "\n" +
        "|" + "    |" * 6 + "\n" +
        "turn=1\n" +
        "player_index=0\n" +
        "bot_target_player=1\n"
    )

    def _load_evasion_board(self, map_data: str | None = None) -> tuple[MapBase, Tile, Tile, OffenseAnalyzer]:
        """Load an evasion test board (9x5 flanking or 7x5 scout) and build an analyzer without a sim."""
        map, general, enemy_general = self.load_map_and_generals_from_string(
            map_data if map_data is not None else self.EVASION_MAP, turn=1, player_index=0, fill_out_tiles=False)
        board = BoardAnalyzer(map, general, None)
        timer = PerformanceTimer()
        timer.begin_move('test')
        tracker = ArmyTracker(map, timer, None)
        analyzer = OffenseAnalyzer(map, board, tracker, FakeOpponentTracker(map), timer)
        return map, general, enemy_general, analyzer

    def test_evasion_uses_both_friendly_sources_and_both_blockers(self) -> None:
        """Both flanking stacks and both enemy stacks decide the safe frontier."""
        map, general, enemy_general, analyzer = self._load_evasion_board()
        north_source = map.At(0, 0)
        south_source = map.At(0, 4)
        north_blocker = Army(map.At(8, 0))
        south_blocker = Army(map.At(8, 4))
        # The txtmap preserves the stack's last-known army, not live visibility.
        north_blocker.value = north_blocker.tile.army - 1
        south_blocker.value = south_blocker.tile.army - 1
        common = dict(
            target_player=1,
            targets=(enemy_general,),
            has_kill_threat=True,
            intergeneral_distance=map.get_distance_between(general, enemy_general),
            turns_left=10,
        )

        both = analyzer.analyze_evasion(
            friendly_sources=(north_source, south_source),
            blockers=(north_blocker, south_blocker), **common)
        self.assertIn(map.At(3, 4), both.friendly_abusable)
        self.assertNotIn(map.At(5, 4), both.friendly_abusable)
        self.assertTrue(both.options)
        self.assertEqual(
            {option.path.tileList[0] for option in both.options},
            {north_source, south_source})
        self.assertTrue(all(both.allows_dive(option.path) for option in both.options))

        no_south_source = analyzer.analyze_evasion(
            friendly_sources=(north_source,),
            blockers=(north_blocker, south_blocker), **common)
        self.assertNotIn(map.At(3, 4), no_south_source.friendly_abusable)

        no_south_blocker = analyzer.analyze_evasion(
            friendly_sources=(north_source, south_source),
            blockers=(north_blocker,), **common)
        self.assertIn(map.At(5, 4), no_south_blocker.friendly_abusable)

        # Overlay provenance: each analyze_evasion owns a fresh ownership matrix, so a
        # reused analyzer never mutates an earlier result's overlay, and every option's
        # tagged first hop still points at the overlay that generated it.
        self.assertEqual(both.overlay.enemy_sources, (north_blocker.tile, south_blocker.tile))
        self.assertIsNot(both.overlay.team_by_tile, no_south_blocker.overlay.team_by_tile)
        self.assertIs(both.options[0].get_first_move().analysis_overlay, both.overlay)

    def test_evasion_prices_current_threat_for_entire_path(self) -> None:
        """Kill-threat doubles the value of every capture on the whole route."""
        map, general, enemy_general, analyzer = self._load_evasion_board()
        source = map.At(0, 0)
        common = dict(
            target_player=1,
            targets=(enemy_general,),
            intergeneral_distance=map.get_distance_between(general, enemy_general),
            turns_left=3,
        )

        for has_kill_threat in (True, False):
            with self.subTest(has_kill_threat=has_kill_threat):
                result = analyzer.analyze_evasion(
                    friendly_sources=(source,),
                    blockers=(),
                    has_kill_threat=has_kill_threat, **common)
                self.assertTrue(result.options)
                self.assertGreaterEqual(
                    len({option.path.length for option in result.options}), 2)
                for option in result.options:
                    self.assertGreater(option.econValue, 0)
                    self.assertEqual(
                        option.econValue,
                        option.raw_capture_econ_value * (2 if has_kill_threat else 1))
                    self.assertGreater(option.path.value, 0)
                    self.assertLess(option.path.value, float(source.army))

        blocked = analyzer.analyze_evasion(
            friendly_sources=(source,),
            blockers=(),
            has_kill_threat=True,
            move_blocked=lambda _a, _b: True, **common)
        self.assertEqual(blocked.options, [])

    def test_evasion_selects_equal_blockers_inside_manhattan_margin(self) -> None:
        """Blockers inside the Manhattan-2 margin join the evasion seed set."""
        map, _, _ = self.load_map_and_generals_from_string(
            self.EVASION_MAP, turn=1, player_index=0, fill_out_tiles=False)
        source = map.At(4, 1)
        targets = (map.At(4, 1), map.At(4, 3))
        quick_kill = Path.from_string(map, '4,1->4,3')
        armies = []
        for x, y, player, value in (
                (6, 1, 1, 19), (5, 0, 1, 19), (6, 0, 1, 25),
                (4, 2, 1, 25), (5, 2, 1, 18), (3, 2, 0, 25)):
            army = Army(map.At(x, y))
            army.player = player
            army.value = value
            armies.append(army)

        blockers = OffenseAnalyzer.find_evasion_blockers(
            map, 1, source, targets, quick_kill, 19.0, armies)
        self.assertEqual([army.tile for army in blockers], [map.At(5, 0), map.At(6, 1)])

    def test_evasion_scouts_hidden_general_without_capturing_land(self) -> None:
        """Scout routes reveal hidden general hypotheses for info-value econ only."""
        map, general, enemy_general, analyzer = self._load_evasion_board(self.SCOUT_MAP)
        candidate1 = map.At(5, 1)
        candidate2 = map.At(5, 3)
        # (5,0) is currently visible (a known-eliminated hypothesis); (5,2) is
        # discovered memory of a ruled-out position - neither may be rewarded.
        known_candidate = map.At(5, 0)
        known_candidate.visible = True
        known_candidate.discovered = True
        eliminated_candidate = map.At(5, 2)
        eliminated_candidate.discovered = True
        eliminated_candidate.visible = False
        for candidate in (candidate1, candidate2):
            candidate.visible = False
            candidate.discovered = False

        corridor = {map.At(x, y) for x, y in ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (4, 1), (4, 2))}
        skip_tiles = set(map.tiles_by_index) - corridor

        result = analyzer.analyze_evasion(
            friendly_sources=(map.At(0, 0),),
            blockers=(),
            target_player=1,
            targets=(candidate1, candidate2, known_candidate, eliminated_candidate),
            has_kill_threat=False,
            intergeneral_distance=0,
            turns_left=8,
            scout_general_positions=True,
            skip_tiles=skip_tiles,
        )

        self.assertEqual(len(result.options), 2)
        options_by_reveal_count = {len(option.scout_reveals): option for option in result.options}
        single = options_by_reveal_count[1]
        double = options_by_reveal_count[2]
        # The one-reveal route takes no land: econ is exactly the information price.
        self.assertEqual(single.scout_reveals, frozenset({candidate1}))
        self.assertEqual(single.path.length, 4)
        self.assertEqual(single.raw_capture_econ_value, 0.0)
        self.assertEqual(single.econValue, 1.0)
        # The overlapping candidate is counted once across the six-step route:
        # (4,0) reveals only candidate1, (4,2) reveals both hypotheses.
        self.assertEqual(double.scout_reveals, frozenset({candidate1, candidate2}))
        self.assertEqual(double.path.length, 6)
        self.assertEqual(double.raw_capture_econ_value, 0.0)
        self.assertEqual(double.econValue, 2.0)
        self.assertTrue(all(
            known_candidate not in option.scout_reveals
            and eliminated_candidate not in option.scout_reveals
            for option in result.options))

        blocked = analyzer.analyze_evasion(
            friendly_sources=(map.At(0, 0),),
            blockers=(),
            target_player=1,
            targets=(candidate1, candidate2),
            has_kill_threat=False,
            intergeneral_distance=0,
            turns_left=8,
            scout_general_positions=True,
            skip_tiles=skip_tiles | {map.At(4, 0), map.At(4, 1), map.At(4, 2)},
        )
        self.assertEqual(blocked.options, [])
