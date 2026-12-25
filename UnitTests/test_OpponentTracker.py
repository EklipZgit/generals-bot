import unittest

from Strategy.OpponentTracker import FogGatherQueue, OpponentTracker
from StrategyModels.OpponentTrackerModels import CycleStatsData
from TestBase import TestBase


class OpponentTrackerUnitTests(unittest.TestCase):
    def test_should_return_false_for_invalid_player_when_checking_if_player_already_attacked_this_round(self):
        opponent_tracker = object.__new__(OpponentTracker)
        opponent_tracker.map = type('MapStub', (), {'team_ids_by_player_index': [0, 1]})()
        opponent_tracker.current_team_cycle_stats = [CycleStatsData(0, [0]), CycleStatsData(1, [1])]

        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(-1))
        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(2))

    def test_should_return_false_when_team_cycle_stats_are_missing_for_player_attack_check(self):
        opponent_tracker = object.__new__(OpponentTracker)
        opponent_tracker.map = type('MapStub', (), {'team_ids_by_player_index': [0, 1]})()
        opponent_tracker.current_team_cycle_stats = [None, CycleStatsData(1, [1])]

        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(0))

    def _build_attack_check_tracker(self, gathered: int, annihilated_visible: int, annihilated_fog: int, fog_available: int, fog_city_army: int) -> OpponentTracker:
        """Build a minimal OpponentTracker stub whose team-1 cycle stats carry the given attack-accounting values."""
        opponent_tracker = object.__new__(OpponentTracker)
        opponent_tracker.map = type('MapStub', (), {'team_ids_by_player_index': [0, 1]})()
        stats = CycleStatsData(1, [1])
        stats.approximate_army_gathered_this_cycle = gathered
        stats.army_annihilated_visible = annihilated_visible
        stats.army_annihilated_fog = annihilated_fog
        stats.approximate_fog_army_available_total = fog_available
        stats.approximate_fog_city_army = fog_city_army
        opponent_tracker.current_team_cycle_stats = [CycleStatsData(0, [0]), stats]
        return opponent_tracker

    def test_should_report_already_attacked_after_emergence_and_visible_annihilation(self):
        # Tests/test_Expansion.py::ExpansionTests.test_should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s:
        # gathered(2) + annihilated(4+0) = 6 >= fog remaining 1 + city 3//2=1 -> attacked.
        opponent_tracker = self._build_attack_check_tracker(2, 4, 0, 1, 3)
        self.assertTrue(opponent_tracker.did_player_already_attack_this_round(1))

    def test_should_report_already_attacked_after_fog_neutral_city_annihilation(self):
        # gathered(-30) + annihilated(0+40) = 10 >= fog remaining 0 + city 2//2=1 -> attacked.
        opponent_tracker = self._build_attack_check_tracker(-30, 0, 40, 0, 2)
        self.assertTrue(opponent_tracker.did_player_already_attack_this_round(1))

    def test_should_report_not_yet_attacked_when_large_fog_army_remains_despite_small_skirmish(self):
        # gathered(10) + annihilated(2+0) = 12 < fog remaining 20 + city 15//2=7 = 27 -> not yet attacked.
        opponent_tracker = self._build_attack_check_tracker(10, 2, 0, 20, 15)
        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(1))


class OpponentTrackerAccountingUnitTests(TestBase):
    def test_should_pull_only_emergence_deficit_from_fog_cities(self):
        mapFile = 'GameContinuationEntries/should_load_map_data___P0YO4V4u8---0--111.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 111, fill_out_tiles=True)
        opponentTracker = OpponentTracker(map)
        stats = opponentTracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        self.assertIsNotNone(stats)
        stats.approximate_fog_army_available_total = 5
        stats.approximate_fog_army_available_total_true = 5
        stats.approximate_fog_city_army = 40

        opponentTracker._execute_emergence(stats, enemyGeneral, 10, enemyGeneral.player)

        self.assertEqual(0, stats.approximate_fog_army_available_total)
        self.assertEqual(35, stats.approximate_fog_city_army)

    def test_should_return_full_city_pull_amount_without_double_counting_it(self):
        stats = CycleStatsData(1, [1])
        stats.approximate_fog_army_available_total = -5
        stats.approximate_fog_army_available_total_true = -5
        stats.approximate_fog_city_army = 40

        opponentTracker = object.__new__(OpponentTracker)
        opponentTracker.calculate_team_fog_tile_data = lambda team: (10, 100, 2, 1)

        pulled = opponentTracker._internal_pull_team_fog_army_from_fog_cities(stats, 5, pullFullCityWorth=True)

        self.assertEqual(20, pulled)
        self.assertEqual(20, stats.approximate_fog_city_army)
        self.assertEqual(-5, stats.approximate_fog_army_available_total)

    def test_should_not_count_retraversal_moves_as_new_city_gathering_capacity(self):
        stats = CycleStatsData(1, [1])
        stats.moves_spent_gathering_fog_tiles = 30
        stats.fog_city_count = 5

        opponentTracker = object.__new__(OpponentTracker)
        opponentTracker._team_lookup_by_player = [0, 1]
        opponentTracker.current_team_cycle_stats = [None, stats]
        opponentTracker.approximate_per_city_gather_distance = 6.0

        self.assertEqual(3, opponentTracker.estimate_fog_city_usage_count_by_cycle_behavior(1))

    def test_should_model_retraversal_moves_as_low_value_fog_gathers(self):
        class PlayerStub(object):
            __slots__ = ('index',)

            def __init__(self, index: int):
                self.index = index

        player = PlayerStub(1)
        gatherQueue = FogGatherQueue(1)
        gatherQueue.set_amount_for_size(1, 4)
        gatherQueue.set_amount_for_size(2, 4)
        gatherQueue.set_amount_for_size(3, 2)
        stats = CycleStatsData(1, [1])
        stats.moves_spent_gathering_fog_tiles = 3

        opponentTracker = object.__new__(OpponentTracker)
        opponentTracker._gather_queues_new_by_player = [FogGatherQueue(0), gatherQueue]
        opponentTracker.approximate_per_city_gather_distance = 6.0
        opponentTracker.last_player_move_type = [None, None]

        opponentTracker._assume_fog_gather_move(player, stats, gatheringAllyTile=False)

        self.assertEqual(1, stats.approximate_army_gathered_this_cycle)
        self.assertEqual(1, stats.approximate_fog_army_available_total)
        self.assertEqual(3, gatherQueue.get_count(2))
        self.assertEqual(2, gatherQueue.get_count(3))


if __name__ == '__main__':
    unittest.main()
