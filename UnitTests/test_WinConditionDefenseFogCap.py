from unittest.mock import patch

from PerformanceTimer import PerformanceTimer
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.map import MapBase, Tile
from bot_ek0x45 import EklipZBot


class WinConditionDefenseFogCapTests(TestBase):
    """Fast unit coverage for WinConditionAnalyzer fog-defense accounting."""
    __slots__ = ()

    @staticmethod
    def _build_map_text(width: int, height: int, tokens: dict[tuple[int, int], str]) -> str:
        rows: list[str] = []
        for y in range(height):
            row: list[str] = []
            for x in range(width):
                token = tokens.get((x, y), '')
                row.append(token.ljust(3))
            rows.append(''.join(row))
        border = '|  ' * width
        return '\n'.join((border, *rows, border, 'aTiles=2', 'bTiles=3'))

    def _load_bot(self, tokens: dict[tuple[int, int], str], width: int, height: int) -> tuple[MapBase, EklipZBot]:
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(width, height, tokens),
            turn=100,
            player_index=0,
            respect_undiscovered=True)
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            botInitOnly=True)
        bot = self.get_debug_render_bot(simHost, gameMap.player_index)
        return bot._map, bot

    def test_visible_defense_excludes_invisible_enemy_fog_tiles(self) -> None:
        map, bot = self._load_bot(
            {
                (0, 0): 'aG1',
                (1, 0): 'a1',
                (5, 0): 'bG1',
                (5, 1): 'b6',
                (5, 2): 'b20',
            },
            width=6,
            height=3)
        target = map.GetTile(5, 0)
        visibleEnemyTile = map.GetTile(5, 1)
        invisibleEnemyTile = map.GetTile(5, 2)
        target.visible = True
        visibleEnemyTile.visible = True
        invisibleEnemyTile.visible = False
        enemy = map.players[1]
        enemy.tiles = [tile for tile in map.get_all_tiles() if tile.player == enemy.index and tile.visible]

        plan = bot.win_condition_analyzer.get_dynamic_turns_visible_defense_plan_against(
            [target],
            maxTurns=10,
            asPlayer=enemy.index,
            timeLimit=0.1)

        self.assertEqual(5, plan.gathered_army)
        self.assertIn(visibleEnemyTile, plan.tileList)
        self.assertNotIn(invisibleEnemyTile, plan.tileList)

    def test_dynamic_attack_caps_phantom_fog_army_to_opponent_prediction(self) -> None:
        for phantomArmy in (20, 30):
            with self.subTest(phantomArmy=phantomArmy):
                map, bot = self._load_bot(
                    {
                        (0, 0): 'aG1',
                        (1, 0): 'a1',
                        (1, 1): 'b8',
                        (2, 2): f'b{phantomArmy}',
                        (6, 3): 'bG1',
                    },
                    width=7,
                    height=4)
                visibleEnemyTile = map.GetTile(1, 1)
                visibleEnemyTile.visible = True
                stats = bot.opponent_tracker.get_current_cycle_stats_by_player(1)
                stats.approximate_fog_army_available_total = 3
                stats.approximate_fog_city_army = 0

                plan = bot.win_condition_analyzer.get_dynamic_turns_approximate_attack_plan_against(
                    map.GetTile(0, 0),
                    maxTurns=10,
                    asPlayer=1,
                    timeLimit=0.1)

                # The visible 8 contributes 5 after the two-step approach; the phantom fog tile
                # contributes only OpponentTracker's three predicted fog army in either size case.
                self.assertEqual(8, plan.gathered_army)
                self.assertIn(visibleEnemyTile, plan.tileList)

    def test_valid_general_positions_limit_target_defense_turns(self) -> None:
        map, bot = self._load_bot(
            {
                (0, 0): 'aG1',
                (1, 0): 'a1',
                (1, 1): 'b8',
                (2, 2): 'b20',
                (6, 3): 'bG1',
            },
            width=7,
            height=4)
        analyzer = bot.win_condition_analyzer
        analyzer.target_player = 1
        analyzer.target_player_location = map.GetTile(2, 2)
        enemy = map.players[1]
        enemy.tileCount = 30
        enemy.tiles = []
        bot.opponent_tracker.get_current_team_scores_by_player(enemy.index).cityCount = 2
        baseAttackTime = max(
            min(analyzer.board_analysis.inter_general_distance, map.remainingCycleTurns),
            analyzer.recommended_offense_plan_turns)
        tileCountUnseen = enemy.tileCount
        self.assertGreater(1 + tileCountUnseen // 2, 1)
        riskTurns: list[int] = []

        def capture_fog_risk_turns(
                player: int,
                cityLimit: int | None = None,
                inTurns: int = 0,
                logContext: str | None = None) -> int:
            riskTurns.append(inTurns)
            return 0

        validPositions: list[Tile] = [map.GetTile(2, 2), map.GetTile(3, 2)]
        with patch.object(bot.opponent_tracker, 'get_approximate_fog_army_risk', new=capture_fog_risk_turns):
            analyzer.is_able_to_contest_enemy_city(PerformanceTimer(), validGeneralPositions=validPositions)

        self.assertEqual(baseAttackTime + 1, riskTurns[0])
