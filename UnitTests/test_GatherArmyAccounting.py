from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from BotModules.BotCityOps import BotCityOps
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


    @staticmethod
    def _build_city_priority_bot(tile_specs, territory_dists, intergeneral_distance=12, tiebreak_penalties=None):
        """Build the narrow analyzer surface the neutral-city priority matrix consumes."""
        max_x = max(tile_specs)
        tiles = []
        owned_tiles = []
        for x in range(max_x + 1):
            if x in tile_specs:
                army, is_general, is_city, is_swamp = tile_specs[x]
                tile = Tile(x, 0, tile=0, army=army, isGeneral=is_general, isCity=is_city,
                            isSwamp=is_swamp, tileIndex=x)
                owned_tiles.append(tile)
            else:
                tile = Tile(x, 0, tile=-1, army=0, tileIndex=x)
            tiles.append(tile)
        board = MapBase(0, None, ['friendly', 'enemy'], 152, [tiles], '')
        for tile in tiles:
            tile.discovered = True
        board.reachable_tiles = set(owned_tiles)
        general = next(tile for tile in owned_tiles if tile.isGeneral)

        enemy_distances = MapMatrix(board, 1000)
        territory_distances = MapMatrix(board, 1000)
        for x, dist in territory_dists.items():
            territory_distances.raw[x] = dist
        gather_weights = MapMatrix(board, 0.0)
        for x, penalty in (tiebreak_penalties or {}).items():
            gather_weights.raw[x] = penalty

        bot = SimpleNamespace(
            _map=board,
            general=general,
            targetPlayer=1,
            board_analysis=SimpleNamespace(
                intergeneral_analysis=SimpleNamespace(bMap=enemy_distances),
                inter_general_distance=intergeneral_distance,
            ),
            territories=SimpleNamespace(territoryDistances=[MapMatrix(board, 1000), territory_distances]),
            city_capture_plan_tiles=set(),
        )
        return bot, board, gather_weights

    def _build_neutral_city_value_matrix(self, bot, board, gather_weights):
        with patch.object(BotGatherOps, 'get_gather_tiebreak_matrix', return_value=gather_weights):
            priority = BotCityOps.build_neutral_city_capture_gather_priority_matrix(bot)
        return build_gather_capture_pure_value_matrix(
            board, 0, None, priority, useTrueValueGathered=True)

    def test_neutral_city_priority_keeps_gatherable_tiles_positive_and_ordered(self):
        """Forward penalties may prefer backwards fuel but cannot disconnect gatherable tiles."""
        bot, board, gather_weights = self._build_city_priority_bot(
            {
                0: (1, True, False, False),
                1: (2, False, False, False),
                2: (3, False, False, False),
                3: (3, False, False, False),
                4: (2, False, False, False),
                5: (1, False, False, False),
            },
            {1: 0, 2: 2, 3: 5, 4: 7, 5: 8},
            tiebreak_penalties={1: -0.2, 2: -0.1, 3: -0.1, 4: -0.2, 5: -0.2},
        )

        values = self._build_neutral_city_value_matrix(bot, board, gather_weights)

        for x in (1, 2, 3, 4):
            self.assertGreaterEqual(values.raw[x] + 1e-9, 0.1, f'{x} should stay gatherable')
        self.assertGreater(values.raw[3], values.raw[2])
        self.assertLessEqual(values.raw[5], 0.0)

    def test_neutral_city_priority_backwards_threes_outscore_forward_threes(self):
        """The positional preference still strongly favors backwards 3s over forward 3s."""
        bot, board, gather_weights = self._build_city_priority_bot(
            {
                0: (1, True, False, False),
                1: (3, False, False, False),
                4: (3, False, False, False),
            },
            {1: 1, 4: 8},
        )

        values = self._build_neutral_city_value_matrix(bot, board, gather_weights)

        self.assertGreater(values.raw[4], values.raw[1] + 3.0)

    def test_neutral_city_priority_large_backwards_stack_bonus_is_bounded(self):
        """A backwards 14-stack gets a capped positional bonus, not runaway phantom value."""
        bot, board, gather_weights = self._build_city_priority_bot(
            {
                0: (1, True, False, False),
                6: (14, False, False, False),
                8: (29, False, True, False),
            },
            {6: 7},
        )

        values = self._build_neutral_city_value_matrix(bot, board, gather_weights)

        self.assertAlmostEqual(15.0, values.raw[6])
        self.assertLess(values.raw[6], values.raw[8])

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
