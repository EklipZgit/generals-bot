import json
from pathlib import Path
from typing import Any
from unittest import TestCase

from Gather.GatherCapturePlan import GatherCapturePlan
from Gather import NetworkXHelpers
from Gather.GatherMaxIterativeSet import gather_max_set_iterative_plan, _reconnect_fast_pcst, _reconnect_steiner_subprune, prune_set_naive, prune_set_to_turns_and_reconnect_with_values
from MapMatrix import MapMatrix
from Models import GatherTreeNode
from base.client.map import MapBase
from base.client.tile import Tile, TILE_MOUNTAIN


_FIXTURE = Path(__file__).with_name('GatherMaxSetFixtures') / 'gather_drained_ones.json'


def _load_call(turn: int) -> tuple[MapBase, list[Tile], MapMatrix[float], MapMatrix[float], dict[str, Any]]:
    """Rebuild a planner call without simulating any game turns or regenerating its matrices."""
    fixture = json.loads(_FIXTURE.read_text(encoding='ascii'))
    call = fixture['calls'][str(turn)]
    cols = fixture['cols']
    grid: list[list[Tile]] = [[] for _ in range(fixture['rows'])]
    tileStates = call['tile_updates']
    for i, row in enumerate(fixture['tiles']):
        (kind, owner, army, city, general, mountain, swamp, desert, lookout, observatory,
         discovered, visible, override) = tileStates.get(str(i), row[:-2])
        y, x = divmod(i, cols)
        tile = Tile(x, y, tile=kind, player=owner, army=army, isCity=city, isGeneral=general, isMountain=mountain,
                    isSwamp=swamp, isDesert=desert, isLookout=lookout, isObservatory=observatory, tileIndex=i)
        tile.discovered = discovered
        tile.visible = visible
        tile.overridePathable = override
        tile._recalc_derived()
        grid[y].append(tile)

    board = MapBase(fixture['player_index'], fixture['teams'], fixture['usernames'], turn, grid, '',
                    modifiers=[i for i, on in enumerate(fixture['modifiers']) if on])
    tiles = board.tiles_by_index
    for tile, row in zip(tiles, fixture['tiles'], strict=True):
        movable, adjacent = row[-2:]
        tile.movable = [tiles[i] for i in movable]
        tile.adjacents = [tiles[i] for i in adjacent]
        tile.overridePathable = tileStates.get(str(tile.tile_index), row[:-2])[-1]
        tile._recalc_derived()
    board.generals = [None if i is None else tiles[i] for i in call['generals']]
    board.pathable_tiles = {tiles[i] for i in call['pathable']}
    board.reachable_tiles = {tiles[i] for i in call['reachable']}

    valueMatrix = MapMatrix[float](board, 0)
    valueMatrix.raw[:] = fixture['value_and_army_matrix']
    for i, value in call['matrix_updates'].items():
        valueMatrix.raw[int(i)] = value
    return board, [tiles[i] for i in call['targets']], valueMatrix, valueMatrix.copy(), call['options']


def _route_to_root(plan: GatherCapturePlan, start: Tile) -> list[Tile]:
    """Read the proposed route from a tile to its destination, or [] if left alone."""
    pending: list[tuple[GatherTreeNode, list[Tile]]] = [(node, [node.tile]) for node in plan.root_nodes]
    while pending:
        node, route = pending.pop()
        if node.tile == start:
            return route
        pending.extend((child, [child.tile, *route]) for child in node.children)
    return []


class GatherMaxSetDirectionTests(TestCase):
    """Captured main-gather calls from the drained-1 continuation in Tests/test_Gather.py."""

    def test_continues_east_after_the_actual_first_gather_move(self) -> None:
        """After moving 2,5 -> 3,5, a shorter all-2s route to the same sink still exists."""
        before, beforeTargets, beforeValue, beforeCost, beforeOptions = _load_call(151)
        after, afterTargets, afterValue, afterCost, afterOptions = _load_call(152)
        self.assertEqual([2, 2, 2], [before.At(x, 5).army for x in (2, 3, 4)])
        self.assertEqual([1, 3, 2], [after.At(x, 5).army for x in (2, 3, 4)])

        # Absolute wall-clock deadlines are deliberately not replayed in algorithm-only tests.
        initial = gather_max_set_iterative_plan(before, beforeTargets, valueMatrix=beforeValue,
                                                armyCostMatrix=beforeCost, **beforeOptions)
        route = _route_to_root(initial, before.At(2, 5))
        self.assertEqual([(2, 5), (3, 5)], [t.coords for t in route[:2]])
        self.assertEqual((9, 5), route[-1].coords)

        self._assert_continues_east(after, afterTargets, afterValue, afterCost, afterOptions)

    def test_does_not_reverse_when_only_its_eastward_move_has_changed(self) -> None:
        """Apply only the move to the t151 snapshot; keep the enemy, targets and weights fixed."""
        board, targets, value, cost, options = _load_call(151)
        source, dest = board.At(2, 5), board.At(3, 5)
        movedArmy = source.army - 1
        source.army = 1
        dest.army += movedArmy
        options['turns'] -= 1
        # Neither matrix is regenerated: isolate the transferable army change.
        for matrix in (value, cost):
            matrix.raw[source.tile_index] -= movedArmy
            matrix.raw[dest.tile_index] += movedArmy
        self._assert_continues_east(board, targets, value, cost, options)

    def _assert_continues_east(self, board: MapBase, targets: list[Tile], value: MapMatrix[float],
                               cost: MapMatrix[float], options: dict[str, Any]) -> None:
        """Check the remaining plan, not just the unrelated move chosen first."""
        plan = gather_max_set_iterative_plan(board, targets, valueMatrix=value, armyCostMatrix=cost, **options)
        self.assertIsNotNone(plan)
        route = _route_to_root(plan, board.At(3, 5))
        self.assertNotIn(board.At(2, 5), route, f'Gather reversed through the tile it drained: {route}')
        self.assertLessEqual(plan.length, options['turns'])
        self.assertEqual([(3, 5), (4, 5)], [t.coords for t in route[:2]])
        self.assertEqual((9, 5), route[-1].coords)
        self.assertTrue(all(t.army > 1 for t in route), route)

    def test_does_not_plan_the_late_crossing_onto_the_drained_tile(self) -> None:
        """Replay the exact call that planned 3,5 -> 2,5 onto a friendly 1."""
        board, targets, value, cost, options = _load_call(156)
        self.assertEqual(1, board.At(2, 5).army)
        self.assertEqual(6, board.At(3, 5).army)
        plan = gather_max_set_iterative_plan(board, targets, valueMatrix=value, armyCostMatrix=cost, **options)
        route = _route_to_root(plan, board.At(3, 5))
        self.assertNotIn(board.At(2, 5), route, f'Gather planned to re-cross its drained tile: {route}')
        self.assertLessEqual(plan.length, options['turns'])

    def test_valuable_army_can_still_use_a_one_army_conduit(self) -> None:
        """Price the transit without banning it, charging the root, or losing physical army."""
        for sourceArmy in (3, 12):
            with self.subTest(sourceArmy=sourceArmy):
                root = Tile(0, 0, tile=0, army=1, isGeneral=True, tileIndex=0)
                conduit = Tile(1, 0, tile=0, army=1, tileIndex=1)
                source = Tile(2, 0, tile=0, army=sourceArmy, tileIndex=2)
                grid = [[root, conduit, source],
                        [Tile(x, 1, tile=TILE_MOUNTAIN, isMountain=True, tileIndex=x + 3) for x in range(3)]]
                for tile in grid[0]:
                    tile.discovered = True
                board = MapBase(0, None, ['friendly', 'enemy'], 150, grid, '')
                value = MapMatrix[float](board, 0)
                value.raw[source.tile_index] = sourceArmy - 1
                cost = value.copy()
                plan = gather_max_set_iterative_plan(board, [root], 2, value, cost, searchingPlayer=0, fastMode=True)
                self.assertEqual([0, 0, sourceArmy - 1], value.raw[:3])
                self.assertEqual(value.raw, cost.raw)
                if sourceArmy == 3:
                    self.assertIsNone(plan)
                else:
                    self.assertIsNotNone(plan)
                    self.assertEqual([source, conduit, root], _route_to_root(plan, source))
                    self.assertEqual(2, plan.length)
                    self.assertEqual(sourceArmy - 1, plan.gathered_army)

    def test_enemy_root_capture_requires_enough_gathered_army(self) -> None:
        """A reverse-search enemy root is still a physical capture, not a free friendly sink."""
        for sourceArmies, expectPlan in (([2], False), ([2, 3], True)):
            with self.subTest(sourceArmies=sourceArmies):
                width = 1 + len(sourceArmies)
                root = Tile(0, 0, tile=0, player=1, army=1, tileIndex=0)
                row = [root]
                for x, army in enumerate(sourceArmies, 1):
                    row.append(Tile(x, 0, tile=0, player=0, army=army, tileIndex=x))
                grid = [row,
                        [Tile(x, 1, tile=TILE_MOUNTAIN, isMountain=True, tileIndex=x + width) for x in range(width)]]
                for tile in row:
                    tile.discovered = True
                board = MapBase(0, None, ['friendly', 'enemy'], 67, grid, '')
                value = MapMatrix[float](board, 0.0)
                cost = MapMatrix[float](board, 0.0)
                value.raw[root.tile_index] = 0.03
                cost.raw[root.tile_index] = -2.0
                for tile in row[1:]:
                    value.raw[tile.tile_index] = tile.army - 1
                    cost.raw[tile.tile_index] = tile.army - 1

                # False matches the main non-true-value gather mode whose wavefront must price
                # the enemy root capture itself; true-value capture-target gathers account that
                # cost in their outer requirement comparison instead.
                plan = gather_max_set_iterative_plan(
                    board, [root], len(sourceArmies), value, cost, searchingPlayer=0, fastMode=True,
                    useTrueValueGathered=False)
                if not expectPlan:
                    self.assertIsNone(plan)
                else:
                    self.assertIsNotNone(plan)
                    self.assertEqual([row[2], row[1], root], _route_to_root(plan, row[2]))
                    self.assertEqual(2, plan.length)
                    self.assertEqual(3, plan.gathered_army)

    def test_equal_value_dead_end_leaf_wins_before_ordinary_sibling(self) -> None:
        """An exactly tied topological dead-end endpoint must win before its only conduit is spent."""
        grid: list[list[Tile]] = []
        tileIndex = 0
        for y in range(3):
            row: list[Tile] = []
            for x in range(4):
                mountain = y != 0 and x != 2
                player = -1
                army = 0
                general = False
                if y == 0:
                    player = 0
                    army = (10, 2, 2, 2)[x]
                    general = x == 0
                elif (x, y) == (2, 1):
                    player = 0
                    army = 2
                tile = Tile(x, y, tile=TILE_MOUNTAIN if mountain else 0, player=player, army=army,
                            isMountain=mountain, isGeneral=general, tileIndex=tileIndex)
                tile.discovered = True
                row.append(tile)
                tileIndex += 1
            grid.append(row)
        board = MapBase(0, None, ['friendly', 'enemy'], 67, grid, '')
        root = grid[0][0]
        corridor = grid[0][1]
        conduit = grid[0][2]
        deadEnd = grid[0][3]
        sibling = grid[1][2]
        value = MapMatrix[float](board, 0.0)
        for tile in (corridor, conduit, deadEnd, sibling):
            value.raw[tile.tile_index] = 1.0
        cost = value.copy()

        plan = gather_max_set_iterative_plan(
            board, [root], 3, value, cost, searchingPlayer=0, fastMode=False,
            useTrueValueGathered=False)

        self.assertIsNotNone(plan)
        self.assertEqual([deadEnd, conduit, corridor, root], _route_to_root(plan, deadEnd))
        self.assertEqual([], _route_to_root(plan, sibling))
        self.assertEqual(3, plan.length)

    def _build_explicit_obstacle_root_board(self) -> tuple[MapBase, Tile, Tile, Tile, Tile, MapMatrix[float], MapMatrix[float]]:
        root = Tile(0, 0, tile=-1, army=40, isCity=True, tileIndex=0)
        near = Tile(1, 0, tile=0, army=21, isGeneral=True, tileIndex=1)
        wall = Tile(2, 0, tile=-1, army=40, isCity=True, tileIndex=2)
        far = Tile(3, 0, tile=0, army=90, tileIndex=3)
        for tile in (root, near, wall, far):
            tile.discovered = True
        board = MapBase(0, None, ['friendly', 'enemy'], 150, [[root, near, wall, far]], '')
        value = MapMatrix[float](board, 0.0)
        value.raw[:] = [-40.0, 20.0, -40.0, 89.0]
        return board, root, near, wall, far, value, value.copy()

    def test_explicit_obstacle_root_is_retained_without_crossing_other_city(self) -> None:
        """A requested costly-neutral destination connects to its approach, not through another city."""
        board, root, near, wall, far, value, cost = self._build_explicit_obstacle_root_board()
        self.assertTrue(root.isObstacle and wall.isObstacle)
        self.assertTrue(root.isPathable and wall.isPathable)
        rootTiles = {root}
        toReconnect = {root, near, far}
        reconnectCount = MapMatrix[int](board, 0)

        def base_case(tile: Tile, distance: int) -> tuple:
            return ()

        reconnects = (
            ('pcst', lambda tileDict: _reconnect_fast_pcst(
                board, root, rootTiles, toReconnect, value, cost, reconnectCount, None, 2, 0,
                base_case, tileDict, 20.0, None)),
            ('steiner', lambda tileDict: _reconnect_steiner_subprune(
                board, root, rootTiles, toReconnect, value, cost, reconnectCount, None, 2, 0,
                base_case, tileDict, None)),
        )
        for iteration, (name, reconnect) in enumerate(reconnects, 1):
            with self.subTest(iteration=iteration, reconnect=name):
                tileDict = {tile: ((), 0) for tile in toReconnect}
                _, _, subset = reconnect(tileDict)
                self.assertEqual({root, near}, subset)
                self.assertNotIn(wall, subset)
                self.assertNotIn(far, subset)
                self.assertIn(root, tileDict)
                self.assertIn(near, tileDict)

    def test_explicit_obstacle_root_is_only_attached_to_legal_approaches(self) -> None:
        """Graph construction exposes the requested city destination without exposing the other city."""
        board, root, near, wall, far, value, _ = self._build_explicit_obstacle_root_board()
        validTiles = {root, near, wall, far}
        graph = NetworkXHelpers.build_networkX_graph_no_obstacles_no_weights(
            board, validTiles=validTiles, obstacleRoots={root})
        self.assertIn(root.tile_index, graph.nodes)
        self.assertIn(near.tile_index, graph.nodes)
        self.assertIn(far.tile_index, graph.nodes)
        self.assertNotIn(wall.tile_index, graph.nodes)
        self.assertTrue(graph.has_edge(root.tile_index, near.tile_index))
        self.assertFalse(graph.has_edge(near.tile_index, wall.tile_index))
        self.assertFalse(graph.has_edge(wall.tile_index, far.tile_index))

        scaled = NetworkXHelpers.build_networkX_graph_flat_weight_mod_scale(
            board, value, validTiles=validTiles, obstacleRoots={root})
        self.assertTrue(scaled.has_edge(root.tile_index, near.tile_index))
        self.assertAlmostEqual(1.0, scaled.edges[root.tile_index, near.tile_index]['weight'])
        self.assertNotIn(wall.tile_index, scaled.nodes)

    def test_naive_prune_retains_at_least_five_non_root_nodes(self) -> None:
        """First-iteration naive prune must keep at least 5 non-root terminals even with small overpruneCutoff or equal-value chains."""
        width = 10
        row = [Tile(x, 0, tile=0, player=0, army=3, isGeneral=(x == 0), tileIndex=x) for x in range(width)]
        for tile in row:
            tile.discovered = True
        board = MapBase(0, None, ['friendly', 'enemy'], 200, [row], '')
        value = MapMatrix[float](board, 0.0)
        for tile in row[1:]:
            value.raw[tile.tile_index] = 2.0
        reconnectCount = MapMatrix[int](board, 0)
        rootTiles = {row[0]}

        toPrune = set(row)
        prune_set_naive(rootTiles, toPrune, 5, value, reconnectCount)
        self.assertEqual(5, len(toPrune) - len(rootTiles))

        toPrune2 = set(row)
        tileDict = {tile: ((), 0) for tile in toPrune2}
        turns, _, reconnected = prune_set_to_turns_and_reconnect_with_values(
            board,
            rootTiles,
            toPrune2,
            turns=10,
            finalTargetTurns=20,
            searchingPlayer=0,
            valueMatrix=value,
            armyCostMatrix=value,
            pruneReconnectCountMatrix=reconnectCount,
            iteration=1,
            baseCaseFunc=lambda tile, dist: (),
            tileDictToPrune=tileDict,
            overpruneCutoff=5,
        )
        self.assertGreaterEqual(len(toPrune2) - len(rootTiles), 5)
        self.assertGreaterEqual(turns, 5)
        self.assertGreaterEqual(len(reconnected) - len(rootTiles), 5)
