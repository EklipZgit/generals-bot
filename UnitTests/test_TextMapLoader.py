from Army import Army
from Path import Path
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase


class TextMapLoaderUnitTests(TestBase):
    """Direct serialization-format coverage for TextMapLoader helpers."""

    def __init__(self, methodName: str = ...) -> None:
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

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

    def test_parse_path_restores_army_remaining_and_econ_value(self):
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=1,
            player_index=0,
            respect_undiscovered=True)

        path = TextMapLoader.parse_path(gameMap, '[11a 3.25v 6t] 1,0->2,0->3,0->4,0->5,0->6,0->6,1')

        self.assertIsNotNone(path)
        self.assertEqual(11, path.value, 'txtmap resume must preserve the army remaining at the end of an expected path')
        self.assertEqual(3.25, path.econValue, 'txtmap resume must preserve serialized path econ value')
        self.assertEqual(6, path.length)
        self.assertIs(gameMap.GetTile(1, 0), path.start.tile)
        self.assertIs(gameMap.GetTile(6, 1), path.tail.tile)

    def test_parse_path_restores_army_remaining_without_econ_value(self):
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=1,
            player_index=0,
            respect_undiscovered=True)

        path = TextMapLoader.parse_path(gameMap, '[2a 3t] 1,0->2,0->3,0->4,0')

        self.assertIsNotNone(path)
        self.assertEqual(2, path.value)
        self.assertEqual(0.0, path.econValue)
        self.assertEqual(3, path.length)

    def test_dumped_army_expected_paths_round_trip_value_metadata(self):
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=1,
            player_index=0,
            respect_undiscovered=True)
        armyTile = gameMap.GetTile(1, 0)
        army = Army(armyTile, 'R')
        army.value = 23
        army.last_seen_turn = 71
        army.last_moved_turn = 70
        expectedPath = Path(11)
        expectedPath.econValue = 3.25
        for coords in ((1, 0), (2, 0), (3, 0), (4, 0)):
            expectedPath.add_next(gameMap.GetTile(*coords))
        army.expectedPaths.append(expectedPath)

        serialized = TextMapLoader.dump_armies(gameMap, {armyTile: army})
        loadedArmies = TextMapLoader.load_armies(gameMap, {'Armies': serialized})

        loadedArmy = loadedArmies[armyTile]
        self.assertEqual(1, len(loadedArmy.expectedPaths))
        loadedPath = loadedArmy.expectedPaths[0]
        self.assertEqual(11, loadedPath.value, 'army expected-path resume must preserve terminal army remaining')
        self.assertEqual(3.25, loadedPath.econValue, 'army expected-path resume must preserve econ value')
        self.assertEqual(70, loadedArmy.last_moved_turn)
        self.assertEqual(71, loadedArmy.last_seen_turn)
