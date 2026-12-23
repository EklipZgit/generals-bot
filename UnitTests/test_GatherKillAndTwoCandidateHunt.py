from unittest.mock import patch

from BotModules.BotCombatOps import BotCombatOps
from Gather import GatherTreeNode
from BotModules.BotRendering import BotRendering
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase
from bot_ek0x45 import EklipZBot


class GatherKillAndTwoCandidateHuntTests(TestBase):
    """Fast direct coverage for gather-kill commitment and two-candidate target selection."""
    __slots__ = ()

    def setUp(self) -> None:
        super().setUp()
        previousRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', previousRandomization)
        MapBase.DO_NOT_RANDOMIZE = True

    @staticmethod
    def _build_map_text(width: int, height: int, tokens: dict[tuple[int, int], str]) -> str:
        rows: list[str] = []
        for y in range(height):
            rows.append(''.join(tokens.get((x, y), '').ljust(3) for x in range(width)))
        border = '|  ' * width
        tileCounts: dict[str, int] = {}
        for token in tokens.values():
            playerChar = token[0]
            tileCounts[playerChar] = tileCounts.get(playerChar, 0) + 1
        stats = [f'{playerChar}Tiles={tileCounts[playerChar]}' for playerChar in sorted(tileCounts)]
        return '\n'.join((border, *rows, border, *stats))

    def _load_bot(
            self,
            tokens: dict[tuple[int, int], str],
            width: int,
            height: int,
            turn: int = 100) -> tuple[MapBase, EklipZBot]:
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(width, height, tokens),
            turn=turn,
            player_index=0,
            respect_undiscovered=True)
        for tile in gameMap.get_all_tiles():
            tile.discovered = True
            tile.visible = True
            if tile.player == -1 and tile.army == 0:
                tile.army = 1
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            botInitOnly=True)
        bot = self.get_debug_render_bot(simHost, gameMap.player_index)
        # The simulator rebuilds player vision during bot construction.
        for tile in bot._map.get_all_tiles():
            tile.discovered = True
            tile.visible = True
            if tile.player == -1 and tile.army == 0:
                tile.army = 1
        bot._map.update(bypassDeltas=True)
        return bot._map, bot

    def _load_gather_kill_bot(
            self,
            extraTokens: dict[tuple[int, int], str] | None = None,
            width: int = 8) -> tuple[MapBase, EklipZBot]:
        tokens = {
            (0, 1): 'aG1',
            (1, 1): 'a1',
            (2, 1): 'a1',
            (7, 1): 'bG1',
        }
        if extraTokens is not None:
            tokens.update(extraTokens)
        gameMap, bot = self._load_bot(tokens, width=width, height=3)
        gameMap.GetTile(0, 1).army = 80
        gameMap.GetTile(1, 1).army = 2
        gameMap.GetTile(2, 1).army = 2
        gameMap.players[0].standingArmy = 84
        gameMap.players[1].standingArmy = 1
        return gameMap, bot

    def test_select_two_candidate_kill_target(self) -> None:
        gameMap, bot = self._load_bot(
            {
                (9, 10): 'aG1',
                (0, 0): 'bG1',
            },
            width=11,
            height=11)

        target, extraTurns = BotCombatOps._select_two_candidate_kill_target(
            bot,
            [gameMap.GetTile(2, 1), gameMap.GetTile(1, 1)],
            gameMap.GetTile(9, 10))

        self.assertEqual(gameMap.GetTile(1, 1), target)
        self.assertEqual(0, extraTurns)

        target, extraTurns = BotCombatOps._select_two_candidate_kill_target(
            bot,
            [gameMap.GetTile(4, 4), gameMap.GetTile(3, 5)],
            gameMap.GetTile(5, 5))

        self.assertEqual(gameMap.GetTile(4, 4), target)
        self.assertEqual(2, extraTurns)

    def test_gather_kill_commitment_txtmap_round_trip(self) -> None:
        gameMap, bot = self._load_gather_kill_bot()
        target = gameMap.GetTile(7, 1)
        bot.committed_gather_kill_target = target
        bot.committed_gather_kill_player = 1
        bot.committed_gather_kill_arrival_turn = 117

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        bot.committed_gather_kill_target = None
        bot.committed_gather_kill_player = -1
        bot.committed_gather_kill_arrival_turn = -1
        bot.load_resume_data(resumeData)

        self.assertIs(target, bot.committed_gather_kill_target)
        self.assertEqual(1, bot.committed_gather_kill_player)
        self.assertEqual(117, bot.committed_gather_kill_arrival_turn)

    def test_guaranteed_gather_kill_launches_when_safe(self) -> None:
        gameMap, bot = self._load_gather_kill_bot()
        target = gameMap.GetTile(7, 1)

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=0), \
                patch.object(bot.win_condition_analyzer, 'get_dynamic_turns_visible_defense_against', return_value=(0, 0)):
            move, path, chance = BotCombatOps._check_for_guaranteed_gather_kill(
                bot,
                1,
                target,
                [target],
                None,
                False,
                0)

        self.assertIsNotNone(move)
        self.assertEqual((0, 1), (move.source.x, move.source.y))
        self.assertEqual((1, 1), (move.dest.x, move.dest.y))
        self.assertIsNone(path)
        self.assertEqual(1.0, chance)
        self.assertIs(target, bot.committed_gather_kill_target)
        self.assertEqual(1, bot.committed_gather_kill_player)
        self.assertEqual(107, bot.committed_gather_kill_arrival_turn)
        self.assertIsNotNone(bot.gatherNodes)
        self.assertIn('QK GATHER KILL p1 73v>4d 7t', bot.viewInfo.infoLines)

    def test_gather_kill_ignores_enemy_army_out_of_reach(self) -> None:
        gameMap, bot = self._load_gather_kill_bot({(27, 1): 'b1'}, width=28)
        gameMap.GetTile(27, 1).army = 160
        gameMap.players[1].standingArmy = 159
        target = gameMap.GetTile(7, 1)

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=0):
            move, _, chance = BotCombatOps._check_for_guaranteed_gather_kill(
                bot, 1, target, [target], None, False, 0)
        self.assertIsNotNone(move)
        self.assertEqual((move.source, move.dest), (gameMap.GetTile(0, 1), gameMap.GetTile(1, 1)))
        self.assertEqual(1.0, chance)

    def test_gather_kill_counts_the_visible_target_garrison(self) -> None:
        gameMap, bot = self._load_gather_kill_bot({(27, 1): 'a1'}, width=28)
        gameMap.GetTile(27, 1).army = 21
        gameMap.players[0].standingArmy = 101
        target = gameMap.GetTile(7, 1)
        target.army = 75
        gameMap.players[1].standingArmy = 74

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=0):
            result = BotCombatOps._check_for_guaranteed_gather_kill(
                bot, 1, target, [target], None, False, 0)
        self.assertEqual((None, None, 0.0), result)
        self.assertIsNone(bot.committed_gather_kill_target)

    def test_gather_kill_respects_tracker_defense_at_arrival(self) -> None:
        gameMap, bot = self._load_gather_kill_bot()
        target = gameMap.GetTile(7, 1)

        def forecast(player: int, cityLimit: int | None = None, inTurns: int = 0) -> int:
            return 80 if player == 1 and inTurns >= 7 else 0

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', side_effect=forecast):
            result = BotCombatOps._check_for_guaranteed_gather_kill(
                bot, 1, target, [target], None, False, 0)
        self.assertEqual((None, None, 0.0), result)
        self.assertIsNone(bot.committed_gather_kill_target)

    def test_winning_all_in_uses_attack_and_defense_at_arrival(self) -> None:
        gameMap, bot = self._load_gather_kill_bot({(27, 1): 'b1'}, width=28)
        gameMap.GetTile(0, 1).army = 160
        gameMap.players[0].standingArmy = 161
        gameMap.GetTile(27, 1).army = 200
        gameMap.players[1].standingArmy = 199
        target = gameMap.GetTile(7, 1)
        bot.targetPlayer = 1
        bot.targetPlayerExpectedGeneralLocation = target
        analyzer = bot.win_condition_analyzer
        analyzer.target_player = 1
        analyzer.target_player_location = target
        analyzer._get_rough_offense(bot.perf_timer)

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=0):
            self.assertTrue(BotCombatOps.determine_should_winning_all_in(bot))
        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=180):
            self.assertFalse(BotCombatOps.determine_should_winning_all_in(bot))

        # No stale attack estimate can switch into a mode on lag-throttled turns.
        gameMap.turn += 1
        self.assertFalse(BotCombatOps.determine_should_winning_all_in(bot))

    def test_gather_kill_prunes_side_leaves_below_defender_marginal_rate(self) -> None:
        # Enemy has 2 cities vs our 1 general (up 1 city => +0.5/t).
        # Side tile (1, 0) has army 2 (+1/t) and side tile (2, 0) has army 3 (+2/t).
        # With enemy 2's in OpponentTracker (threshold 1.5/t): prune 2's, keep 3's.
        # With enemy 3's in OpponentTracker (threshold 2.5/t): prune both 2's and 3's.
        for enemyMaxTileSize, expectedThreshold, expectThreeKept in (
            (2, 1.5, True),
            (3, 2.5, False),
        ):
            with self.subTest(enemyMaxTileSize=enemyMaxTileSize):
                gameMap, bot = self._load_gather_kill_bot({
                    (1, 0): 'a2',
                    (2, 0): 'a3',
                })
                gameMap.GetTile(1, 0).army = 2
                gameMap.GetTile(2, 0).army = 3
                target = gameMap.GetTile(7, 1)
                bot.opponent_tracker.get_current_team_scores_by_player(1).cityCount = 2
                enQueue = bot.opponent_tracker.get_player_gather_queue(1)
                enQueue.set_amount_for_size(2, 0)
                enQueue.set_amount_for_size(3, 0)
                enQueue.set_amount_for_size(enemyMaxTileSize, 5)

                with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=0),                         patch.object(bot.win_condition_analyzer, 'get_dynamic_turns_visible_defense_against', return_value=(0, 0)):
                    move, _, _ = BotCombatOps._check_for_guaranteed_gather_kill(
                        bot,
                        1,
                        target,
                        [target],
                        None,
                        False,
                        0)

                self.assertIsNotNone(move)
                self.assertIsNotNone(bot.gatherNodes)
                self.assertAlmostEqual(
                    expectedThreshold,
                    BotCombatOps._get_gather_kill_min_leaf_army_per_turn(bot, 1, bot.gatherNodes))
                treeTiles = {n.tile for n in GatherTreeNode.iterate_tree_nodes(bot.gatherNodes)}
                self.assertNotIn(gameMap.GetTile(1, 0), treeTiles, '2-army leaf (1.0/t) must always be pruned here')
                if expectThreeKept:
                    self.assertIn(gameMap.GetTile(2, 0), treeTiles, '3-army leaf (2.0/t) must be kept when threshold is 1.5/t')
                else:
                    self.assertNotIn(gameMap.GetTile(2, 0), treeTiles, '3-army leaf (2.0/t) must be pruned when threshold is 2.5/t')

    def test_gather_kill_refuses_when_visible_stack_threatens_general(self) -> None:
        gameMap, bot = self._load_gather_kill_bot({(0, 0): 'b1'})
        gameMap.GetTile(0, 0).army = 40
        gameMap.players[1].standingArmy = 41
        target = gameMap.GetTile(7, 1)

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', return_value=0), \
                patch.object(bot.win_condition_analyzer, 'get_dynamic_turns_visible_defense_against', return_value=(0, 0)):
            move, path, chance = BotCombatOps._check_for_guaranteed_gather_kill(
                bot,
                1,
                target,
                [target],
                None,
                False,
                0)

        self.assertIsNone(move)
        self.assertIsNone(path)
        self.assertEqual(0.0, chance)
        self.assertIsNone(bot.committed_gather_kill_target)
        self.assertEqual(-1, bot.committed_gather_kill_player)
        self.assertEqual(-1, bot.committed_gather_kill_arrival_turn)

    def test_gather_kill_refuses_when_ffa_third_party_can_counterattack(self) -> None:
        gameMap, bot = self._load_gather_kill_bot({
            (0, 0): 'c1',
            (7, 0): 'cG1',
        })
        target = gameMap.GetTile(7, 1)

        def thirdPartyRisk(player: int, cityLimit=None, inTurns: int = 0, logContext=None) -> int:
            return 30 if player == 2 and inTurns > 0 else 0

        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', side_effect=thirdPartyRisk), \
                patch.object(bot.win_condition_analyzer, 'get_dynamic_turns_visible_defense_against', return_value=(0, 0)):
            move, path, chance = BotCombatOps._check_for_guaranteed_gather_kill(
                bot,
                1,
                target,
                [target],
                None,
                False,
                0)

        self.assertIsNone(move)
        self.assertIsNone(path)
        self.assertEqual(0.0, chance)
        self.assertIsNone(bot.committed_gather_kill_target)
        self.assertEqual(-1, bot.committed_gather_kill_player)
        self.assertEqual(-1, bot.committed_gather_kill_arrival_turn)
