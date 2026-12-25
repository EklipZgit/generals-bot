import unittest

import ExpandUtils
from Models import Move
from base.client.map import MapBase
from base.client.tile import Tile


class FindAllTwoMoveEdgeCapCombinationsTests(unittest.TestCase):
    """Direct tests for ExpandUtils.find_all_two_move_edge_cap_combinations.

    The 3-move pull-back path adjacentTile -> move.source -> move.dest -> otherEn
    retraverses friendly move.source. When adjacentTile and otherEn complete a
    4-connected 2x2 with move.source/move.dest and adjacentTile alone can afford
    the direct adjacentTile -> otherEn -> move.dest double capture, the friendly
    retraverse is strictly dominated and must not be produced.
    """

    WIDTH = 9
    HEIGHT = 13

    def _build_map(self, owned: dict[tuple[int, int], tuple[int, int]]) -> tuple[MapBase, dict[tuple[int, int], Tile]]:
        """owned maps (x, y) -> (player, army); every other tile is neutral army 0."""
        tiles: dict[tuple[int, int], Tile] = {}
        rows = []
        for y in range(self.HEIGHT):
            row = []
            for x in range(self.WIDTH):
                player, army = owned.get((x, y), (-1, 0))
                tile = Tile(x, y, army=army, player=player, tileIndex=y * self.WIDTH + x)
                row.append(tile)
                tiles[(x, y)] = tile
            rows.append(row)
        return MapBase(0, None, ['a', 'b'], 100, rows, ''), tiles

    @staticmethod
    def _produced_coords(paths: list) -> list[list[tuple[int, int]]]:
        return [[(t.x, t.y) for t in path.tileList] for path in paths]

    def _run_combos(self, owned: dict[tuple[int, int], tuple[int, int]], source: tuple[int, int], dest: tuple[int, int]):
        board, tiles = self._build_map(owned)
        leafMove = Move(tiles[source], tiles[dest])
        return ExpandUtils.find_all_two_move_edge_cap_combinations(
            board, [leafMove], searchingPlayer=0, targetTeam=1, shouldLog=False)

    def test_omits_dominated_2x2_friendly_uturn_when_adjacent_can_direct_capture(self):
        """(6,11)=13 can itself go 6,11->7,11->7,12 capturing both enemies, so 6,11->6,12->7,12->7,11 is dominated."""
        paths = self._run_combos(
            {
                (6, 11): (0, 13),
                (6, 12): (0, 2),
                (7, 12): (1, 2),
                (7, 11): (1, 3),
            },
            source=(6, 12), dest=(7, 12))

        produced = self._produced_coords(paths)
        self.assertNotIn(
            [(6, 11), (6, 12), (7, 12), (7, 11)],
            produced)
        # the shorter 3-move pull is still produced
        self.assertIn(
            [(6, 11), (6, 12), (7, 12)],
            produced)

    def test_keeps_2x2_pull_when_adjacent_alone_cannot_afford_direct_double_cap(self):
        """(6,11)=5 cannot afford 5->7,11(2)->7,12(4) alone (needs 9), but combined 5+5-1=9 captures both."""
        paths = self._run_combos(
            {
                (6, 11): (0, 5),
                (6, 12): (0, 5),
                (7, 12): (1, 4),
                (7, 11): (1, 2),
            },
            source=(6, 12), dest=(7, 12))

        produced = self._produced_coords(paths)
        self.assertIn(
            [(6, 11), (6, 12), (7, 12), (7, 11)],
            produced)

    def test_keeps_non_uturn_three_move_edge_cap_combination(self):
        """(8,12) is not adjacent to (6,11), so the 2x2 domination does not apply and the path stays."""
        paths = self._run_combos(
            {
                (6, 11): (0, 13),
                (6, 12): (0, 2),
                (7, 12): (1, 2),
                (8, 12): (1, 2),
            },
            source=(6, 12), dest=(7, 12))

        produced = self._produced_coords(paths)
        self.assertIn(
            [(6, 11), (6, 12), (7, 12), (8, 12)],
            produced)


if __name__ == '__main__':
    unittest.main()
