import unittest

from Strategy.OpponentTracker import FogGatherQueue, OpponentTracker, TeamAttackData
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

    def test_should_report_already_attacked_when_large_visible_attack_stack_emerged(self):
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
        # a 200-army stack visible on a non-city tile counts via visible_army_large, so
        # fogAvail(30) + city(0)//2 = 30 <= gathered(0) + visible(199) -> attacked.
        big_stack = type('TileStub', (), {'visible': True, 'isCity': False, 'isGeneral': False, 'army': 200})()
        small_tile = type('TileStub', (), {'visible': True, 'isCity': False, 'isGeneral': False, 'army': 2})()
        opponent_tracker = self._build_attack_check_tracker(0, 0, 0, 30, 0)
        opponent_tracker.map.players = [None, type('PlayerStub', (), {'tiles': [big_stack, small_tile]})()]
        opponent_tracker.assumed_player_average_tile_values = [0.0, 1.0]
        self.assertTrue(opponent_tracker.did_player_already_attack_this_round(1))

    def test_should_report_not_yet_attacked_when_only_small_visible_tiles_and_large_fog_army_remains(self):
        # Small border 1s/2s at or below the cutoff never count as attack army, so with
        # 200 fog army still unaccounted the answer stays False.
        small_a = type('TileStub', (), {'visible': True, 'isCity': False, 'isGeneral': False, 'army': 2})()
        small_b = type('TileStub', (), {'visible': True, 'isCity': False, 'isGeneral': False, 'army': 3})()
        invisible_big = type('TileStub', (), {'visible': False, 'isCity': False, 'isGeneral': False, 'army': 200})()
        opponent_tracker = self._build_attack_check_tracker(10, 0, 0, 200, 30)
        opponent_tracker.map.players = [None, type('PlayerStub', (), {'tiles': [small_a, small_b, invisible_big]})()]
        opponent_tracker.assumed_player_average_tile_values = [0.0, 1.0]
        # cutoff = 1.0 * 1.5 + 1.0 = 2.5: army-2 and army-3 tiles... army 3 > 2.5 counts 2 army;
        # gathered = 10 + 2 = 12 < 200 + 15 = 215 -> not attacked.
        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(1))

    def test_should_credit_defender_team_annihilation_when_we_kill_visible_enemy_stack(self):
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
        # at t791 our (11,7)->(11,6) capture killed ~196 visible enemy army; the defender team's
        # cycle stats must receive the annihilation credit or did_player_already_attack_this_round
        # flips back to False once visible_army_large drops to zero, reactivating the core sink.
        opponent_tracker = object.__new__(OpponentTracker)
        team_ids = [0, 1]
        opponent_tracker.map = type('MapStub', (), {
            'team_ids_by_player_index': team_ids,
            'players': [type('P', (), {'tiles': []})(), type('P', (), {'tiles': []})()],
        })()
        opponent_tracker.map.is_player_on_team_with = lambda a, b: team_ids[a] == team_ids[b]
        enemy_stats = CycleStatsData(0, [0])
        enemy_stats.approximate_army_gathered_this_cycle = -50
        enemy_stats.approximate_fog_army_available_total = 0
        enemy_stats.approximate_fog_city_army = 0
        our_stats = CycleStatsData(1, [1])
        opponent_tracker.current_team_cycle_stats = [enemy_stats, our_stats]
        opponent_tracker._team_lookup_by_player = [0, 1]
        opponent_tracker.last_player_move_type = {}

        source = type('TileStub', (), {'delta': type('D', (), {'armyDelta': -150})()})()
        dest = type('TileStub', (), {
            'delta': type('D', (), {'oldOwner': 0, 'expectedDelta': 0, 'oldArmy': 147, 'gainedSight': False})(),
            'player': 1,
            'army': 3,
            'isCity': False,
            'visible': True,
        })()
        player = type('PlayerStub', (), {'index': 1, 'last_move': (source, dest, False)})()

        opponent_tracker._check_visible_move(player, our_stats)

        # attacker credit: 150 moved in - 3 surviving on dest = 147
        self.assertEqual(147, our_stats.army_annihilated_visible)
        # defender (enemy) team must receive the same annihilation credit
        self.assertEqual(147, enemy_stats.army_annihilated_visible)
        # with the enemy stack dead, the defender-side credit keeps did_player_already_attack True:
        # gathered = -50 + 147 = 97 >= fogAvail(0) + city(0)//2 = 0
        self.assertTrue(opponent_tracker.did_player_already_attack_this_round(0))
    def test_should_stay_already_attacked_when_gathered_drifts_negative_from_fog_expansions(self):
        # y03CneSyk t75..99: _assume_fog_empty_tile_capture_move decrements
        # approximate_army_gathered_this_cycle and increments number_assumed_two_expansions_...
        # as the opponent expands in fog, so the counter must be added back or the check
        # flips back to False once fogAvail hits 0 (re-activating FE core sink mid-launch).
        opponent_tracker = self._build_attack_check_tracker(-6, 0, 0, 0, 0)
        opponent_tracker.current_team_cycle_stats[1].number_assumed_two_expansions_that_may_be_fog_distance = 12
        # gathered = -6 + 12 = 6 >= fogAvail(0) + city(0)//2 = 0 -> still attacked.
        self.assertTrue(opponent_tracker.did_player_already_attack_this_round(1))
        # Sanity: without the fog-expansion counter the same stats would NOT count as attacked.
        opponent_tracker.current_team_cycle_stats[1].number_assumed_two_expansions_that_may_be_fog_distance = 0
        opponent_tracker.current_team_cycle_stats[1].approximate_fog_army_available_total = 1
        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(1))


    def test_should_report_not_yet_attacked_when_unemerged_fog_gather_and_cities_remain(self):
        """M-6B1aDlJ t710 (Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push):
        fog-gathered army that has not emerged is pre-attack gathering, not committed attack
        army, so a big unemerged fog mass plus fog cities must read as not-yet-attacked even
        with a leftover visible stack and a small border skirmish on the books."""
        # gathered 35 - unemerged 31 + annihilated 10 + visible leftover stack 32 = 46 committed;
        # unemerged 31 + fogCity 90//2 = 76 > 46 -> not yet attacked.
        big_leftover = type('TileStub', (), {'visible': True, 'isCity': False, 'isGeneral': False, 'army': 33})()
        opponent_tracker = self._build_attack_check_tracker(35, 10, 0, 31, 90)
        opponent_tracker.map.players = [None, type('PlayerStub', (), {'tiles': [big_leftover]})()]
        opponent_tracker.assumed_player_average_tile_values = [0.0, 1.0]
        self.assertFalse(opponent_tracker.did_player_already_attack_this_round(1))

        # gathered 50 - unemerged 50 + annihilated 3 = 3 committed;
        # unemerged 50 + fogCity 0//2 = 50 > 3 -> not yet attacked.
        opponent_tracker = self._build_attack_check_tracker(50, 3, 0, 50, 0)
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
