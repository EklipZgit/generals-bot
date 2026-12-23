from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.map import MapBase


class GameSimulatorMoveAssertionsTests(TestBase):
    """set_move_assertions accepts (x, y) coordinate pairs anywhere it accepts Tiles."""

    def __init__(self, methodName: str = ...) -> None:
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    @staticmethod
    def _build_map_text() -> str:
        """Open 7x7 map with generals at opposite corners."""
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

    def _load_sim_host(self) -> tuple[MapBase, GameSimulatorHost]:
        gameMap, general = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=1,
            player_index=0,
            respect_undiscovered=True)
        # army to spend on the marched route
        gameMap.GetTile(1, 0).army = 40
        gameMap.GetTile(1, 0).player = general.player
        # every player afk: no EklipZBot instances are created at all, so these tests stay
        # fast unit tests of the assertion machinery - queued moves still apply because the
        # move-queue override in setup_and_get_moves sits outside the afk check.
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            afkPlayers=[p for p in range(len(gameMap.players))])
        return gameMap, simHost

    def test_coord_pair_route_chains_like_tiles(self):
        """A leading ((src),(dst)) pair plus bare coord pairs asserts the chained hop route."""
        gameMap, simHost = self._load_sim_host()
        player = gameMap.player_index
        simHost.queue_player_moves_str(player, '1,0->1,1->1,3')
        simHost.set_move_assertions([
            ((1, 0), (1, 1)),
            (1, 2),
            (1, 3),
        ])
        simHost.run_sim(run_real_time=False, turn_time=0.0, turns=3)

    def test_coord_pairs_mix_with_tiles_and_iterables(self):
        """Tiles, coord pairs, wildcard None, and iterable sides interoperate on both tuple sides."""
        gameMap, simHost = self._load_sim_host()
        player = gameMap.player_index
        simHost.queue_player_moves_str(player, '1,0->1,1->1,3')
        simHost.set_move_assertions([
            (gameMap.At(1, 0), (1, 1)),
            ((1, 1), [gameMap.At(1, 2), gameMap.At(2, 1)]),
            (None, (1, 3)),
        ])
        simHost.run_sim(run_real_time=False, turn_time=0.0, turns=3)

    def test_coord_pair_assertion_fails_on_divergent_move(self):
        """A wrong destination surfaces as an AssertionError naming the sim turn."""
        gameMap, simHost = self._load_sim_host()
        player = gameMap.player_index
        simHost.queue_player_moves_str(player, '1,0->1,1->1,3')
        simHost.set_move_assertions([
            ((1, 0), (1, 1)),
            (2, 1),
        ])
        with self.assertRaises(AssertionError) as ctx:
            simHost.run_sim(run_real_time=False, turn_time=0.0, turns=3)
        self.assertIn('turn 2', str(ctx.exception))
