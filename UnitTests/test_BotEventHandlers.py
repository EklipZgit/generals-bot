import unittest
from unittest.mock import Mock

from ArmyTracker import ArmyTracker
from BotModules.BotEventHandlers import BotEventHandlers
from Sim.TextMapLoader import TextMapLoader
from Strategy.WinConditionAnalyzer import WinConditionAnalyzer
from Territory import TerritoryClassifier
from base.client.map import MapBase
from base.client.tile import Tile
from bot_ek0x45 import EklipZBot


class BotEventHandlerTests(unittest.TestCase):
    def _capture_aggression(
            self, old_owner: int, new_owner: int, territory: int, *,
            is_city: bool = False, bulk_transfer: bool = False, gained_sight: bool = False
    ) -> list[float]:
        """Return player aggression after a single ownership-change event."""
        tile = Tile(0, 0, tile=new_owner, player=new_owner, army=1, isCity=is_city, tileIndex=0)
        map = MapBase(0, [0, 1, 0, 3], ['us', 'enemy', 'ally', 'bystander'], 80, [[tile]], '')
        tile.delta.oldOwner = old_owner
        tile.delta.newOwner = new_owner
        tile.delta.gainedSight = gained_sight
        if bulk_transfer:
            map._capture_transfer_tiles.add(tile)
        bot = EklipZBot()
        bot._map = map
        bot.territories = TerritoryClassifier(map)
        bot.territories.territoryMap[tile] = territory
        bot.armyTracker = Mock(spec=ArmyTracker)
        bot.win_condition_analyzer = Mock(spec=WinConditionAnalyzer)

        BotEventHandlers.handle_tile_captures(bot, tile)
        return [player.aggression_factor for player in map.players]

    def test_outgoing_land_captures_provoke_at_half_the_incoming_rate(self) -> None:
        """Apply the same weights in both directions, halving only our capture."""
        for territory, is_city, expected in ((0, False, 30), (1, False, 5), (3, False, 10), (0, True, 350)):
            with self.subTest(territory=territory, city=is_city):
                reverse_territory = 1 - territory if territory < 2 else territory
                self.assertEqual([0, expected, 0, 0], self._capture_aggression(0, 1, territory, is_city=is_city))
                self.assertEqual([0, expected / 2, 0, 0], self._capture_aggression(1, 0, reverse_territory, is_city=is_city))

    def test_non_attack_ownership_changes_do_not_provoke(self) -> None:
        """Neutral, allied, third-party and inherited land does not count as our attack."""
        self.assertEqual([0, 0, 0, 0], self._capture_aggression(-1, 0, 0))
        self.assertEqual([0, 0, 0, 0], self._capture_aggression(2, 0, 2))
        self.assertEqual([0, 0, 0, 0], self._capture_aggression(1, 3, 1))
        self.assertEqual([0, 0, 0, 0], self._capture_aggression(1, 0, 1, bulk_transfer=True))
        self.assertEqual([0, 0, 0, 0], self._capture_aggression(1, 0, 1, gained_sight=True))

    def test_fractional_aggression_resumes_from_txtmap(self) -> None:
        """Both new fractional scores and legacy integer scores restore without loss."""
        tile = Tile(0, 0, tile=0, player=0, army=1, tileIndex=0)
        map = MapBase(0, None, ['us', 'enemy', 'other'], 80, [[tile]], '')
        self.addCleanup(setattr, Tile, 'PATHABLE_CITY_THRESHOLD', Tile.PATHABLE_CITY_THRESHOLD)
        TextMapLoader.load_map_data_into_map(map, {'bAggressionFactor': '2.5', 'cAggressionFactor': '45'})
        self.assertEqual(2.5, map.players[1].aggression_factor)
        self.assertEqual(45, map.players[2].aggression_factor)

    def test_player_last_move_round_trips_through_txtmap_metadata(self) -> None:
        """The exact inferred per-turn enemy move, including half-ness, must survive txtmap resume."""
        tiles = [[Tile(x, y, tileIndex=y * 3 + x) for x in range(3)] for y in range(3)]
        map = MapBase(0, None, ['enemy', 'us'], 80, tiles, '')
        source = map.GetTile(1, 2)
        dest = map.GetTile(1, 1)
        map.players[0].last_move = (source, dest, True)

        serialized = TextMapLoader.dump_player_last_move(map.players[0].last_move)
        self.assertEqual('1,2>1,1>True', serialized)

        map.players[0].last_move = None
        TextMapLoader.load_map_data_into_map(map, {'aLastMove': serialized})
        restored = map.players[0].last_move
        self.assertIsNotNone(restored)
        restoredSource, restoredDest, restoredMoveHalf = restored
        self.assertIs(source, restoredSource)
        self.assertIs(dest, restoredDest)
        self.assertTrue(restoredMoveHalf)
