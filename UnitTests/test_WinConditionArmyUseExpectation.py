import typing

from BotModules.BotRendering import BotRendering
from bot_ek0x45 import EklipZBot
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase


class WinConditionArmyUseExpectationTests(TestBase):
    """Pure state/serialization coverage for the round-level all-army-use expectation."""

    EXPECT_KEY = 'wca_expect_to_use_all_army_this_round'

    @staticmethod
    def _build_map_text() -> str:
        rows = (
            'A......',
            '.......',
            '.......',
            '.......',
            '.......',
            '.......',
            '......B')
        tileTextByCell = {
            '.': '   ',
            'A': 'aG1',
            'B': 'bG1',
        }
        border = '|  ' * len(rows[0])
        mapRows = [''.join(tileTextByCell[cell] for cell in row) for row in rows]
        return '\n'.join((border, *mapRows, border, 'aTiles=1', 'bTiles=1'))

    def _load_bot_on_open_map(self, turn: int) -> typing.Tuple[MapBase, EklipZBot]:
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=turn,
            player_index=0,
            respect_undiscovered=True)
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            botInitOnly=True)
        bot = self.get_debug_render_bot(simHost, gameMap.player_index)
        return gameMap, bot

    def test_round_start_threshold_tracks_less_than_50_standing_army(self):
        _, bot = self._load_bot_on_open_map(turn=1)
        analyzer = bot.win_condition_analyzer

        for standingArmy, expected in ((49, True), (50, False), (51, False)):
            with self.subTest(standingArmy=standingArmy):
                bot.player.standingArmy = standingArmy
                bot._map.turn = 50

                analyzer._update_expect_to_use_all_army_this_round()

                self.assertEqual(expected, analyzer.expect_to_use_all_army_this_round)

    def test_expectation_is_round_pinned_off_round_start(self):
        _, bot = self._load_bot_on_open_map(turn=1)
        analyzer = bot.win_condition_analyzer
        analyzer.expect_to_use_all_army_this_round = True
        bot.player.standingArmy = 100
        bot._map.turn = 51

        analyzer._update_expect_to_use_all_army_this_round()

        self.assertTrue(analyzer.expect_to_use_all_army_this_round)

    def test_expectation_survives_txtmap_round_trip(self):
        _, bot = self._load_bot_on_open_map(turn=59)
        bot.win_condition_analyzer.expect_to_use_all_army_this_round = True

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        self.assertIn(self.EXPECT_KEY, resumeData)

        bot.win_condition_analyzer.expect_to_use_all_army_this_round = False
        bot.load_resume_data(resumeData)

        self.assertTrue(bot.win_condition_analyzer.expect_to_use_all_army_this_round)

    def test_explicit_serialized_false_wins_over_legacy_backfill(self):
        _, bot = self._load_bot_on_open_map(turn=59)
        bot.win_condition_analyzer.expect_to_use_all_army_this_round = True

        bot.load_resume_data({self.EXPECT_KEY: 'False'})

        self.assertFalse(bot.win_condition_analyzer.expect_to_use_all_army_this_round)

    def test_legacy_txtmap_backfills_true_before_turn_150(self):
        for turn in (59, 149):
            with self.subTest(turn=turn):
                _, bot = self._load_bot_on_open_map(turn=turn)

                self.assertTrue(bot.win_condition_analyzer.expect_to_use_all_army_this_round)

    def test_legacy_txtmap_does_not_backfill_after_turn_150(self):
        _, bot = self._load_bot_on_open_map(turn=151)

        self.assertFalse(bot.win_condition_analyzer.expect_to_use_all_army_this_round)
