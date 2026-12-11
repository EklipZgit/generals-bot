from unittest import TestCase
from unittest.mock import patch

from BotModules.BotGatherOps import BotGatherOps
from Gather.GatherPrune import prune_mst_to_army_with_values
from Gather.GatherUtils import build_gather_capture_pure_value_matrix, convert_contiguous_tile_tree_to_gather_capture_plan
from MapMatrix import MapMatrix
from Models import GatherTreeNode
from base.client.map import MapBase
from base.client.tile import Tile
from bot_ek0x45 import EklipZBot


class GatherArmyAccountingTests(TestCase):
    @staticmethod
    def _build_line(*tiles: Tile) -> MapBase:
        """Build a row of known tiles without running a bot turn."""
        for tile in tiles:
            tile.discovered = True
        return MapBase(0, None, ['friendly', 'enemy'], 152, [list(tiles)], '')

    def test_enemy_traversal_deducts_signed_army_cost_on_each_tile(self) -> None:
        """Moving 12 through defenders of 2 and 3 sends 4 to the destination."""
        root = Tile(0, 0, tile=0, army=1, tileIndex=0)
        nearDefender = Tile(1, 0, tile=1, army=3, tileIndex=1)
        farDefender = Tile(2, 0, tile=1, army=2, tileIndex=2)
        source = Tile(3, 0, tile=0, army=12, tileIndex=3)
        board = self._build_line(root, nearDefender, farDefender, source)
        armyCost = build_gather_capture_pure_value_matrix(board, 0, None, useTrueValueGathered=True)
        self.assertEqual([-4, -3], armyCost.raw[1:3])

        plan = convert_contiguous_tile_tree_to_gather_capture_plan(
            board, [root], {root, nearDefender, farDefender, source}, 0,
            override_army_cost_matrix=armyCost)

        self.assertEqual([(source, farDefender), (farDefender, nearDefender), (nearDefender, root)],
                         [(move.source, move.dest) for move in plan.get_move_list()])
        self.assertEqual(4, plan.gathered_army)
        self.assertEqual(4, plan.root_nodes[0].value)

    def test_weighted_gather_scores_rank_but_do_not_supply_army(self) -> None:
        """A strategic preference for the 6-stack can pick it, but it only sends 5."""
        larger = Tile(0, 0, tile=0, army=8, tileIndex=0)
        root = Tile(1, 0, tile=0, army=1, isGeneral=True, tileIndex=1)
        preferred = Tile(2, 0, tile=0, army=6, tileIndex=2)
        board = self._build_line(larger, root, preferred)
        bot = EklipZBot()
        bot._map = board
        bot.general = root
        bot._expansion_value_matrix = MapMatrix[float](board, 0.0)
        bot.perf_timer.begin_move(board.turn)
        gatherWeights = MapMatrix[float](board, 0.0)
        gatherWeights.raw[preferred.tile_index] = 8.0

        def leaf_order(tile: Tile, parent: tuple | None) -> tuple:
            """Give the direct helper a leaf order independent of game-wide analyzers."""
            return (tile.army,)

        with patch.object(BotGatherOps, 'get_gather_tiebreak_matrix', return_value=gatherWeights):
            move, gathered, turns, _ = BotGatherOps.get_gather_to_target_tiles(
                bot, [root], 1.0, 1, targetArmy=1, useTrueValueGathered=True,
                leafMoveSelectionValueFunc=leaf_order)
            self.assertIsNotNone(move)
            self.assertEqual((preferred, root), (move.source, move.dest))
            self.assertEqual(1, turns)
            self.assertEqual(5, gathered)
            self.assertEqual((None, -1, -1, None), BotGatherOps.get_gather_to_target_tiles(
                bot, [root], 1.0, 1, targetArmy=10, useTrueValueGathered=True,
                leafMoveSelectionValueFunc=leaf_order))

    def test_reported_army_only_counts_retained_gather_nodes(self) -> None:
        """An unfunded enemy leaf is pruned and does not change the delivered total."""
        donor = Tile(0, 0, tile=0, army=8, tileIndex=0)
        root = Tile(1, 0, tile=0, army=1, tileIndex=1)
        unfunded = Tile(2, 0, tile=1, army=4, tileIndex=2)
        board = self._build_line(donor, root, unfunded)
        armyCost = build_gather_capture_pure_value_matrix(board, 0, None, useTrueValueGathered=True)
        plan = convert_contiguous_tile_tree_to_gather_capture_plan(
            board, [root], {donor, root, unfunded}, 0, override_army_cost_matrix=armyCost)

        self.assertEqual(1, plan.length)
        self.assertNotIn(unfunded, plan.tileSet)
        self.assertEqual(7, plan.root_nodes[0].value)
        self.assertEqual(7, plan.gathered_army)

    def test_army_prune_can_drop_an_expensive_branch_as_a_unit(self) -> None:
        """Spend one move on the nearby 7 army, not two more to net another 1."""
        nearby = Tile(0, 0, tile=0, army=8, tileIndex=0)
        root = Tile(1, 0, tile=-1, army=6, isCity=True, tileIndex=1)
        defender = Tile(2, 0, tile=1, army=5, tileIndex=2)
        distant = Tile(3, 0, tile=0, army=8, tileIndex=3)
        board = self._build_line(nearby, root, defender, distant)
        plan = convert_contiguous_tile_tree_to_gather_capture_plan(
            board, [root], {nearby, root, defender, distant}, 0)
        self.assertEqual(3, plan.length)

        turns, army, roots = prune_mst_to_army_with_values(
            plan.root_nodes, 7, 0, board.team_ids_by_player_index, board.turn,
            allowBranchPrune=True)

        self.assertEqual((1, 7), (turns, army))
        self.assertEqual([nearby], [node.tile for node in roots[0].children])

    def test_pruned_enemy_city_no_longer_charges_growth(self) -> None:
        """An enemy leaf with no donor is removed and cannot tax the real gather."""
        nearby = Tile(0, 0, tile=0, army=8, tileIndex=0)
        root = Tile(1, 0, tile=-1, army=6, isCity=True, tileIndex=1)
        unreachable = Tile(2, 0, tile=1, army=4, isCity=True, tileIndex=2)
        board = self._build_line(nearby, root, unreachable)
        rootNode = GatherTreeNode(root, None)
        friendlyNode = GatherTreeNode(nearby, root)
        enemyNode = GatherTreeNode(unreachable, root)
        friendlyNode.value, enemyNode.value = 7, -5
        friendlyNode.gatherTurns = enemyNode.gatherTurns = 1
        friendlyNode.trunkDistance = enemyNode.trunkDistance = 1
        rootNode.children = [friendlyNode, enemyNode]
        rootNode.value, rootNode.gatherTurns = 2, 2

        turns, army, roots = prune_mst_to_army_with_values(
            [rootNode], 7, 0, board.team_ids_by_player_index, turn=153)

        self.assertEqual((1, 7), (turns, army))
        self.assertEqual([nearby], [node.tile for node in roots[0].children])
