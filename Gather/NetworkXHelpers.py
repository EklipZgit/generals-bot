import time
import typing
from dataclasses import dataclass

import logbook
import networkx as nx

import DebugHelper
from Gather import GatherDebug
from Interfaces import MapMatrixInterface
from ViewInfo import ViewInfo
from base.client.map import MapBase
from base.client.tile import Tile


WeightedAdjacencyList = list[tuple[tuple[int, float], ...]]
WeightedAdjacencyData = tuple[WeightedAdjacencyList, int]


@dataclass(slots=True)
class WeightedAdjacencyGraphResult:
    graph: nx.Graph | None
    weighted_adjacency: WeightedAdjacencyList
    node_count: int
    graph_node_count: int
    node_present: tuple[bool, ...]
    node_order: tuple[int, ...]
    edge_weights: dict[int, float]


def get_undirected_edge_key(node_a: int, node_b: int) -> int:
    if node_a < node_b:
        return (node_a << 32) | node_b
    return (node_b << 32) | node_a


def _record_weighted_adjacency_edge(
        weighted_adjacency_lists: list[list[tuple[int, float]]],
        node_present: list[bool],
        node_order: list[int],
        edge_weights: dict[int, float],
        node_a: int,
        node_b: int,
        weight: float,
) -> None:
    if not node_present[node_a]:
        node_present[node_a] = True
        node_order.append(node_a)
    if not node_present[node_b]:
        node_present[node_b] = True
        node_order.append(node_b)
    weighted_adjacency_lists[node_a].append((node_b, weight))
    weighted_adjacency_lists[node_b].append((node_a, weight))
    edge_weights[get_undirected_edge_key(node_a, node_b)] = weight


def get_connected_component_from_weighted_adjacency(
        weighted_adjacency: WeightedAdjacencyList,
        seed_node: int,
) -> set[int]:
    """Return the same connected node set as nx.node_connected_component for this simple graph."""
    component = {seed_node}
    pending = [seed_node]
    while pending:
        node = pending.pop()
        for neighbor, _ in weighted_adjacency[node]:
            if neighbor not in component:
                component.add(neighbor)
                pending.append(neighbor)
    return component


def _attach_obstacle_roots(
        graph: nx.Graph | None,
        obstacleRoots: typing.AbstractSet[Tile] | None,
        validTiles: typing.Container[Tile],
        bannedTiles: typing.Container[Tile] | None,
        weight: float | None = None,
        weighted_adjacency_lists: list[list[tuple[int, float]]] | None = None,
        node_present: list[bool] | None = None,
        node_order: list[int] | None = None,
        edge_weights: dict[int, float] | None = None,
) -> None:
    """Attach explicitly seeded, capturable obstacles to their legal approaches."""
    if not obstacleRoots:
        return
    for root in sorted(obstacleRoots, key=lambda tile: tile.tile_index):
        if not root.isObstacle or not root.isPathable:
            continue
        # UnitTests.test_GatherMaxSetDirection.GatherMaxSetDirectionTests.test_explicit_obstacle_root_is_only_attached_to_legal_approaches
        # covers intentionally requested costly-neutral destinations: the root itself becomes a graph node,
        # but only non-obstacle legal approaches are connected; other obstacles are never exposed as neighbors.
        if graph is not None:
            graph.add_node(root.tile_index)
        if node_present is not None and node_order is not None and not node_present[root.tile_index]:
            node_present[root.tile_index] = True
            node_order.append(root.tile_index)
        for approach in root.movable:
            if (approach in validTiles and not approach.isObstacle and approach.isPathable
                    and (bannedTiles is None or approach not in bannedTiles)):
                if weight is None:
                    if graph is not None:
                        graph.add_edge(root.tile_index, approach.tile_index)
                else:
                    if graph is not None:
                        graph.add_edge(root.tile_index, approach.tile_index, weight=weight)
                    if (weighted_adjacency_lists is not None and node_present is not None
                            and node_order is not None and edge_weights is not None):
                        _record_weighted_adjacency_edge(
                            weighted_adjacency_lists,
                            node_present,
                            node_order,
                            edge_weights,
                            root.tile_index,
                            approach.tile_index,
                            weight)


def build_networkX_graph_no_obstacles_no_weights(
        map: MapBase,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        obstacleRoots: typing.AbstractSet[Tile] | None = None,
) -> nx.Graph:
    """
    Uses a base weight and then subtracts the value from the 'weightModeMatrix' for creating the edge weights between tiles.

    @param map:
    @param bannedTiles:
    @param validTiles:
    @param obstacleRoots: explicitly required capturable obstacle destinations to materialize as terminal graph nodes.
    @return:
    """
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    for tile in validTiles:
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            continue

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index
        # UnitTests.test_Gather_Bulk.GatherBulkTests.test_prune_set_by_articulation_points_handles_isolated_valid_tiles covers gather plans where reconnect pruning leaves isolated candidate tiles; NetworkX only creates edge endpoints implicitly, so isolated tiles must be explicit nodes before pruning can remove them.
        g.add_node(tileIndex)
        if right and right in validTiles:
            if not right.isObstacle and (not bannedTiles or right not in bannedTiles):
                g.add_edge(tileIndex, right.tile_index)
        if down and down in validTiles:
            if not down.isObstacle and (not bannedTiles or down not in bannedTiles):
                g.add_edge(tileIndex, down.tile_index)

    _attach_obstacle_roots(g, obstacleRoots, validTiles, bannedTiles)

    nextTime = time.perf_counter()
    logbook.info(f'networkX basic graph itself built in {1000.0 * (nextTime - start):.2f}ms')
    return g


def build_networkX_graph_flat_weight_mod_subtract(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        baseWeight: int = 1,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        viewInfo: ViewInfo | None = None
) -> nx.Graph:
    """
    Uses a base weight and then subtracts the value from the 'weightModeMatrix' for creating the edge weights between tiles.

    @param map:
    @param weightModMatrix:
    @param baseWeight:
    @param bannedTiles:
    @param validTiles:
    @return:
    """
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    for tile in validTiles:
        fromWeight = baseWeight
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            fromWeight += baseWeight * 1000

        fromWeight -= weightModMatrix.raw[tile.tile_index]

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index
        if right and right in validTiles:
            weight = fromWeight
            if right.isObstacle or (bannedTiles and right in bannedTiles):
                weight += baseWeight * 1000

            weight -= weightModMatrix.raw[right.tile_index]

            g.add_edge(tileIndex, right.tile_index, weight=weight)
            if viewInfo:
                viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{weight:.2f}'.lstrip('0')
        if down and down in validTiles:
            weight = fromWeight
            if down.isObstacle or (bannedTiles and down in bannedTiles):
                weight += baseWeight * 1000

            weight -= weightModMatrix.raw[down.tile_index]

            g.add_edge(tileIndex, down.tile_index, weight=weight)
            if viewInfo:
                viewInfo.bottomLeftGridText.raw[tileIndex] = f'{weight:.2f}'.lstrip('0')

    nextTime = time.perf_counter()
    logbook.info(f'networkX weight graph itself built in {nextTime - start:.5f}s')
    return g


def build_networkX_graph_flat_weight_mod_divide_min_offset(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        baseOffset: float = 0,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        viewInfo: ViewInfo | None = None
) -> nx.Graph:
    """
    Divides 1 over the offset adjusted value of the two tiles crossed via edges, plus baseWeight.
    So with baseOffset 3, and tileA value 10 and tileB value -5, when the min value is -10 and the max value is 100 would result in:
    offset = (-minValue) = +10
    1 / (3 + (10 + 10) + (-5 + 10))
    =
    1/28

    In the same setup,
    C val 30 and D val 20 would be
    1 / (3 + 40 + 30) or 1/73

    @param map:
    @param weightModMatrix:
    @param baseOffset:
    @param bannedTiles:
    @param validTiles:
    @param viewInfo: if provided, will update the viewInfo with the connection values.
    @return:
    """
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    # maxW = max(weightModMatrix.raw[t.tile_index] for t in validTiles)
    minW = min(weightModMatrix.raw[t.tile_index] for t in validTiles)
    offset = -minW
    logbook.info(f'minW was {minW:.3f}')

    for tile in validTiles:
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            continue
        fromWeight = baseOffset

        fromWeight += weightModMatrix.raw[tile.tile_index] + offset

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index
        if right and right in validTiles:
            weight = fromWeight
            if not right.isObstacle and (not bannedTiles or right not in bannedTiles):
                weight += weightModMatrix.raw[right.tile_index] + offset
                if weight <= 0.0:
                    weight = 0.0000000001
                divided = 1/weight
                g.add_edge(tileIndex, right.tile_index, weight=divided)
                if viewInfo:
                    viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{divided:.3f}'.lstrip('0')
        if down and down in validTiles:
            weight = fromWeight
            if not down.isObstacle and (not bannedTiles or down not in bannedTiles):
                weight += weightModMatrix.raw[down.tile_index] + offset
                if weight <= 0.0:
                    weight = 0.0000000001
                divided = 1/weight
                g.add_edge(tileIndex, down.tile_index, weight=divided)
                if viewInfo:
                    viewInfo.bottomLeftGridText.raw[tileIndex] = f'{divided:.3f}'.lstrip('0')

    nextTime = time.perf_counter()
    logbook.info(f'networkX weight divis graph itself built in {nextTime - start:.5f}s')
    return g



def build_networkX_graph_flat_weight_mod_divide_min_offset_squared(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        baseOffset: float = 0,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        viewInfo: ViewInfo | None = None
) -> nx.Graph:
    """
    Divides 1 over the offset adjusted value of the two tiles crossed via edges, plus baseWeight.
    So with baseOffset 3, and tileA value 10 and tileB value -5, when the min value is -10 and the max value is 100 would result in:
    offset = (-minValue) = +10
    1 / (3 + (10 + 10) + (-5 + 10))
    =
    1/28

    In the same setup,
    C val 30 and D val 20 would be
    1 / (3 + 40 + 30) or 1/73

    @param map:
    @param weightModMatrix:
    @param baseOffset:
    @param bannedTiles:
    @param validTiles:
    @param viewInfo: if provided, will update the viewInfo with the connection values.
    @return:
    """
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    # maxW = max(weightModMatrix.raw[t.tile_index] for t in validTiles)
    minW = min(weightModMatrix.raw[t.tile_index] for t in validTiles)
    offset = -minW
    logbook.info(f'minW was {minW:.3f}')

    for tile in validTiles:
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            continue
        fromWeight = baseOffset

        fromWeight += weightModMatrix.raw[tile.tile_index] + offset

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index
        if right and right in validTiles:
            weight = fromWeight
            if not right.isObstacle and (not bannedTiles or right not in bannedTiles):
                weight += weightModMatrix.raw[right.tile_index] + offset
                if weight <= 0.0:
                    weight = 0.0000001
                divided = 1000/weight/weight
                g.add_edge(tileIndex, right.tile_index, weight=divided)
                if viewInfo:
                    viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{divided:.3f}'.lstrip('0')
        if down and down in validTiles:
            weight = fromWeight
            if not down.isObstacle and (not bannedTiles or down not in bannedTiles):
                weight += weightModMatrix.raw[down.tile_index] + offset
                if weight <= 0.0:
                    weight = 0.0000001
                divided = 1000/weight/weight
                g.add_edge(tileIndex, down.tile_index, weight=divided)
                if viewInfo:
                    viewInfo.bottomLeftGridText.raw[tileIndex] = f'{divided:.3f}'.lstrip('0')

    nextTime = time.perf_counter()
    logbook.info(f'networkX weight divis graph itself built in {nextTime - start:.5f}s')
    return g


def build_networkX_graph_flat_weight_mod_divide_neg_scale(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        baseOffset: float = 0,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        viewInfo: ViewInfo | None = None
) -> nx.Graph:
    """
    Divides 1 over the offset adjusted value of the two tiles crossed via edges, plus baseWeight.
    So with baseOffset 3, and tileA value 10 and tileB value -5, when the min value is -10 and the max value is 100 would result in:
    offset = (-minValue) = +10
    1 / (3 + (10 + 10) + (-5 + 10))
    =
    1/28

    In the same setup,
    C val 30 and D val 20 would be
    1 / (3 + 40 + 30) or 1/73

    @param map:
    @param weightModMatrix:
    @param baseOffset:
    @param bannedTiles:
    @param validTiles:
    @param viewInfo: if provided, will update the viewInfo with the connection values.
    @return:
    """
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    # maxW = max(weightModMatrix.raw[t.tile_index] for t in validTiles)
    minW = min(weightModMatrix.raw[t.tile_index] for t in validTiles) * 2
    # offset = -minW
    logbook.info(f'minW was {minW:.3f}')

    for tile in validTiles:
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            continue
        fromWeight = baseOffset

        fromWeight += weightModMatrix.raw[tile.tile_index]

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index
        if right and right in validTiles:
            weight = fromWeight
            if not right.isObstacle and (not bannedTiles or right not in bannedTiles):
                weight += weightModMatrix.raw[right.tile_index]
                if weight > 0:
                    divided = 1/weight
                else:
                    divided = -weight
                g.add_edge(tileIndex, right.tile_index, weight=divided)
                if viewInfo:
                    viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{divided:.3f}'.lstrip('0')
        if down and down in validTiles:
            weight = fromWeight
            if not down.isObstacle and (not bannedTiles or down not in bannedTiles):
                weight += weightModMatrix.raw[down.tile_index]
                if weight > 0:
                    divided = 1/weight
                else:
                    divided = -weight
                g.add_edge(tileIndex, down.tile_index, weight=divided)
                if viewInfo:
                    viewInfo.bottomLeftGridText.raw[tileIndex] = f'{divided:.3f}'.lstrip('0')

    nextTime = time.perf_counter()
    logbook.info(f'networkX weight divis graph itself built in {nextTime - start:.5f}s')
    return g


def build_weighted_adjacency_graph_flat_weight_mod_scale(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        scaleToMin: float = 0.0,
        scaleToMax: float = 1.0,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        negate: bool = True,
        viewInfo: ViewInfo | None = None,
        obstacleRoots: typing.AbstractSet[Tile] | None = None,
        include_graph: bool = True,
) -> WeightedAdjacencyGraphResult:
    """
    Divides 1 over the offset adjusted value of the two tiles crossed via edges, plus baseWeight.
    So with baseOffset 3, and tileA value 10 and tileB value -5, when the min value is -10 and the max value is 100 would result in:
    offset = (-minValue) = +10
    1 / (3 + (10 + 10) + (-5 + 10))
    =
    1/28

    In the same setup,
    C val 30 and D val 20 would be
    1 / (3 + 40 + 30) or 1/73

    @param map:
    @param weightModMatrix:
    @param scaleToMin:
    @param scaleToMax:
    @param bannedTiles:
    @param validTiles:
    @param negate: if True (the default) higher value matrix values will result in lower weight.
    @param obstacleRoots: explicitly required capturable obstacle destinations to materialize as terminal graph nodes.
    @return:
    """
    start = time.perf_counter()

    g = nx.Graph() if include_graph else None
    node_count = len(map.tiles_by_index)
    weighted_adjacency_lists: list[list[tuple[int, float]]] = [[] for _ in range(node_count)]
    node_present: list[bool] = [False] * node_count
    node_order: list[int] = []
    edge_weights: dict[int, float] = {}
    if not validTiles:
        validTiles = map.pathable_tiles

    if validTiles:
        maxW = max(weightModMatrix.raw[t.tile_index] * 2 for t in validTiles)
        minW = min(weightModMatrix.raw[t.tile_index] * 2 for t in validTiles)
        width = maxW - minW
    else:
        maxW = 0.0
        minW = 0.0
        width = 1.0

    if negate:
        (scaleToMin, scaleToMax) = (scaleToMax, scaleToMin)

    targetWidth = scaleToMax - scaleToMin

    for tile in validTiles:
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            continue

        fromWeight = weightModMatrix.raw[tile.tile_index]

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index
        if right and right in validTiles:
            weight = fromWeight
            if not right.isObstacle and (not bannedTiles or right not in bannedTiles):
                weight += weightModMatrix.raw[right.tile_index] - minW
                scaled = weight / width
                scaledUp = scaled * targetWidth
                scaledVal = scaledUp + scaleToMin

                if GatherDebug.USE_DEBUG_LOGGING:
                    logbook.info(f'scaled {weightModMatrix.raw[tile.tile_index]:.2f} + {weightModMatrix.raw[right.tile_index]:.2f} to {scaledVal:.3f}')
                if g is not None:
                    g.add_edge(tileIndex, right.tile_index, weight=scaledVal)
                _record_weighted_adjacency_edge(
                    weighted_adjacency_lists,
                    node_present,
                    node_order,
                    edge_weights,
                    tileIndex,
                    right.tile_index,
                    scaledVal)
                if viewInfo:
                    viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{scaledVal:.3f}'.lstrip('0')

        if down and down in validTiles:
            weight = fromWeight
            if not down.isObstacle and (not bannedTiles or down not in bannedTiles):
                weight += weightModMatrix.raw[down.tile_index] - minW
                scaled = weight / width
                scaledUp = scaled * targetWidth
                scaledVal = scaledUp + scaleToMin

                if GatherDebug.USE_DEBUG_LOGGING:
                    logbook.info(f'scaled {weightModMatrix.raw[tile.tile_index]:.2f} + {weightModMatrix.raw[down.tile_index]:.2f} to {scaledVal:.3f}')
                if g is not None:
                    g.add_edge(tileIndex, down.tile_index, weight=scaledVal)
                _record_weighted_adjacency_edge(
                    weighted_adjacency_lists,
                    node_present,
                    node_order,
                    edge_weights,
                    tileIndex,
                    down.tile_index,
                    scaledVal)
                if viewInfo:
                    viewInfo.bottomLeftGridText.raw[tileIndex] = f'{scaledVal:.3f}'.lstrip('0')

    _attach_obstacle_roots(
        g,
        obstacleRoots,
        validTiles,
        bannedTiles,
        weight=max(scaleToMin, scaleToMax),
        weighted_adjacency_lists=weighted_adjacency_lists,
        node_present=node_present,
        node_order=node_order,
        edge_weights=edge_weights)

    nextTime = time.perf_counter()
    if DebugHelper.IS_DEBUGGING:
        logbook.info(f'networkX weight scaled graph itself built in {nextTime - start:.5f}s | toMin {scaleToMin:.2f} toMax {scaleToMax:.2f}  (sourceMin {minW:.2f} sourceMax {maxW:.2f})')

    weighted_adjacency: WeightedAdjacencyList = [tuple(edges) for edges in weighted_adjacency_lists]
    return WeightedAdjacencyGraphResult(
        graph=g,
        weighted_adjacency=weighted_adjacency,
        node_count=node_count,
        graph_node_count=sum(node_present),
        node_present=tuple(node_present),
        node_order=tuple(node_order),
        edge_weights=edge_weights)


def build_networkX_graph_flat_weight_mod_scale(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        scaleToMin: float = 0.0,
        scaleToMax: float = 1.0,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        negate: bool = True,
        viewInfo: ViewInfo | None = None,
        obstacleRoots: typing.AbstractSet[Tile] | None = None,
) -> nx.Graph:
    """Compatibility wrapper returning only the NetworkX graph."""
    return build_weighted_adjacency_graph_flat_weight_mod_scale(
        map,
        weightModMatrix,
        scaleToMin,
        scaleToMax,
        bannedTiles,
        validTiles,
        negate,
        viewInfo,
        obstacleRoots).graph


def build_networkX_graph_flat_value_and_weight_mod(
        map: MapBase,
        weightModMatrix: MapMatrixInterface[float],
        valueMatrix: MapMatrixInterface[float],
        baseWeight: int = 1,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        valuePropName: str = 'value',
        viewInfo: ViewInfo | None = None
) -> nx.Graph:
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    for tile in validTiles:
        fromWeight = baseWeight
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            fromWeight += baseWeight * 1000

        fromWeight -= weightModMatrix.raw[tile.tile_index]

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index

        props = {valuePropName: valueMatrix.raw[tileIndex]}
        g.add_node(tileIndex, **props)

        if right and right in validTiles:
            weight = fromWeight
            if right.isObstacle or (bannedTiles and right in bannedTiles):
                weight += baseWeight * 1000

            weight -= weightModMatrix.raw[right.tile_index]

            g.add_edge(tileIndex, right.tile_index, weight=weight)
            if viewInfo:
                viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{weight:.2f}'.lstrip('0')
        if down and down in validTiles:
            weight = fromWeight
            if down.isObstacle or (bannedTiles and down in bannedTiles):
                weight += baseWeight * 1000

            weight -= weightModMatrix.raw[down.tile_index]

            g.add_edge(tileIndex, down.tile_index, weight=weight)
            if viewInfo:
                viewInfo.bottomLeftGridText.raw[tileIndex] = f'{weight:.2f}'.lstrip('0')

    nextTime = time.perf_counter()
    logbook.info(f'networkX weight/value graph itself built in {nextTime - start:.5f}s')
    return g


def build_networkX_graph_flat_value(
        map: MapBase,
        valueMatrix: MapMatrixInterface[float],
        baseWeight: int = 1,
        bannedTiles: typing.Container[Tile] | None = None,
        validTiles: typing.Set[Tile] | None = None,
        valuePropName: str = 'value',
        viewInfo: ViewInfo | None = None
) -> nx.Graph:
    start = time.perf_counter()

    g = nx.Graph()
    if not validTiles:
        validTiles = map.pathable_tiles

    for tile in validTiles:
        fromWeight = baseWeight
        if tile.isObstacle or (bannedTiles is not None and tile in bannedTiles):
            fromWeight += baseWeight * 1000

        right = map.GetTile(tile.x + 1, tile.y)
        down = map.GetTile(tile.x, tile.y + 1)
        tileIndex = tile.tile_index

        props = {valuePropName: valueMatrix.raw[tileIndex]}
        g.add_node(tileIndex, **props)

        if right and right in validTiles:
            weight = fromWeight
            if right.isObstacle or (bannedTiles and right in bannedTiles):
                weight += baseWeight * 1000

            g.add_edge(tileIndex, right.tile_index, weight=weight)
            if viewInfo:
                viewInfo.bottomMidRightGridText.raw[tileIndex] = f'{weight:.2f}'.lstrip('0')
        if down and down in validTiles:
            weight = fromWeight
            if down.isObstacle or (bannedTiles and down in bannedTiles):
                weight += baseWeight * 1000

            g.add_edge(tileIndex, down.tile_index, weight=weight)
            if viewInfo:
                viewInfo.bottomLeftGridText.raw[tileIndex] = f'{weight:.2f}'.lstrip('0')

    nextTime = time.perf_counter()
    logbook.info(f'networkX w=1 value graph itself built in {nextTime - start:.5f}s')
    return g