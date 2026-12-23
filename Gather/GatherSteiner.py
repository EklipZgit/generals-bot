import heapq
import itertools
import time
import typing

import networkx as nx

import logbook
from pcst_fast import pcst_fast

from . import build_networkX_graph_flat_weight_mod_subtract
from . import NetworkXHelpers
from Interfaces import TileSet
from MapMatrix import MapMatrixInterface, MapMatrix
from base.client.map import MapBase, Tile


def build_network_x_steiner_tree(
        map: MapBase,
        requiredTiles: typing.Iterable[Tile],
        weightMod: MapMatrixInterface[float],
        searchingPlayer=-2,
        baseWeight: int = 1,
        bannedTiles: typing.Container[Tile] | None = None
        # faster: bool = False
) -> typing.Set[Tile]:
    """
    Builds an arbitrarily sized steiner tree (connected to includingTiles) based on some baseWeight.
    Non-iterative, this just does single network x steiner tree.
    This is O(E + V log(V)) where E is the number of valid movables (edges) and V is the number of vertices in the map.

    @param map:
    @param requiredTiles:
    @param searchingPlayer:
    @param weightMod:
    @param baseWeight:
    @param bannedTiles:
    @return:
    """
    # bannedTiles = None
    start = time.perf_counter()
    ogStart = start
    g = build_networkX_graph_flat_weight_mod_subtract(map, weightMod, baseWeight, bannedTiles=bannedTiles)

    # artPoints = nx.algorithms.articulation_points(g)

    nextTime = time.perf_counter()
    logbook.info(f'networkX graph build in {nextTime - start:.5f}s')

    includedNodes = build_network_x_steiner_tree_from_arbitrary_nx_graph(map, g, requiredTiles)

    complete = time.perf_counter() - ogStart
    logbook.info(f'networkX steiner calculated {len(includedNodes)} node subtree in {complete:.5f}s')

    return includedNodes


def _nearest_terminal_dijkstra(weighted_adjacency: typing.List[typing.Tuple[typing.Tuple[int, float], ...]], terminal_nodes: typing.List[int], node_count: int) -> typing.Tuple[typing.List[float | None], typing.List[int | None]]:
    """
    Multi-source Dijkstra that tracks only each node's nearest terminal.

    networkx.multi_source_dijkstra materializes a full path list for every node, but
    Mehlhorn only ever reads path[0]. This preserves NetworkX's first-shortest-path
    tie behavior (equal-distance entries never replace an already-seen node) while
    avoiding that per-node list construction. Gather nodes are nonnegative tile indexes,
    so dense arrays avoid hundreds of thousands of dict insertions and lookups.
    """
    distances: typing.List[float | None] = [None] * node_count
    seen: typing.List[float | None] = [None] * node_count
    nearest_terminal: typing.List[int | None] = [None] * node_count
    insertion_counter = itertools.count()
    fringe: typing.List[typing.Tuple[float, int, int]] = []
    for source in terminal_nodes:
        seen[source] = 0
        nearest_terminal[source] = source
        heapq.heappush(fringe, (0, next(insertion_counter), source))

    while fringe:
        distance, _, node = heapq.heappop(fringe)
        if distances[node] is not None:
            continue
        distances[node] = distance
        node_terminal = nearest_terminal[node]
        for neighbor, edge_weight in weighted_adjacency[node]:
            neighbor_distance = distance + edge_weight
            if distances[neighbor] is not None:
                continue
            neighbor_seen = seen[neighbor]
            if neighbor_seen is None or neighbor_distance < neighbor_seen:
                seen[neighbor] = neighbor_distance
                nearest_terminal[neighbor] = node_terminal
                heapq.heappush(fringe, (neighbor_distance, next(insertion_counter), neighbor))

    return distances, nearest_terminal


def _bidirectional_dijkstra_path_undirected(weighted_adjacency: typing.List[typing.Tuple[typing.Tuple[int, float], ...]], source: int, target: int) -> typing.List[int]:
    """
    Exact-output local specialization of networkx.bidirectional_dijkstra for simple undirected graphs.

    NetworkX routes every edge through a weight adapter function and indexed dist/pred/seen lists.
    Gather only uses string edge weights on undirected integer-node graphs, so reading the weight
    directly preserves the same relaxation and insertion-counter tie ordering at substantially
    less Python overhead.
    """
    if source == target:
        return [source]

    forward_dists: typing.Dict[int, float] = {}
    backward_dists: typing.Dict[int, float] = {}
    forward_preds: typing.Dict[int, int | None] = {source: None}
    backward_preds: typing.Dict[int, int | None] = {target: None}
    forward_seen: typing.Dict[int, float] = {source: 0}
    backward_seen: typing.Dict[int, float] = {target: 0}
    forward_fringe: typing.List[typing.Tuple[float, int, int]] = []
    backward_fringe: typing.List[typing.Tuple[float, int, int]] = []
    insertion_counter = itertools.count()
    heapq.heappush(forward_fringe, (0, next(insertion_counter), source))
    heapq.heappush(backward_fringe, (0, next(insertion_counter), target))
    final_distance = None
    meet_node = None
    direction = 1
    while forward_fringe and backward_fringe:
        direction = 1 - direction
        if direction == 0:
            distance, _, node = heapq.heappop(forward_fringe)
            if node in forward_dists:
                continue
            forward_dists[node] = distance
            if node in backward_dists:
                break
            for neighbor, edge_weight in weighted_adjacency[node]:
                neighbor_distance = distance + edge_weight
                if neighbor in forward_dists:
                    if neighbor_distance < forward_dists[neighbor]:
                        raise ValueError('Contradictory paths found: negative weights?')
                elif neighbor not in forward_seen or neighbor_distance < forward_seen[neighbor]:
                    forward_seen[neighbor] = neighbor_distance
                    heapq.heappush(forward_fringe, (neighbor_distance, next(insertion_counter), neighbor))
                    forward_preds[neighbor] = node
                    if neighbor in backward_seen:
                        final_distance_here = neighbor_distance + backward_seen[neighbor]
                        if final_distance is None or final_distance > final_distance_here:
                            final_distance = final_distance_here
                            meet_node = neighbor
        else:
            distance, _, node = heapq.heappop(backward_fringe)
            if node in backward_dists:
                continue
            backward_dists[node] = distance
            if node in forward_dists:
                break
            for neighbor, edge_weight in weighted_adjacency[node]:
                neighbor_distance = distance + edge_weight
                if neighbor in backward_dists:
                    if neighbor_distance < backward_dists[neighbor]:
                        raise ValueError('Contradictory paths found: negative weights?')
                elif neighbor not in backward_seen or neighbor_distance < backward_seen[neighbor]:
                    backward_seen[neighbor] = neighbor_distance
                    heapq.heappush(backward_fringe, (neighbor_distance, next(insertion_counter), neighbor))
                    backward_preds[neighbor] = node
                    if neighbor in forward_seen:
                        final_distance_here = neighbor_distance + forward_seen[neighbor]
                        if final_distance is None or final_distance > final_distance_here:
                            final_distance = final_distance_here
                            meet_node = neighbor
        if (direction == 0 and node in backward_dists) or (direction == 1 and node in forward_dists):
            break

    if meet_node is None:
        raise nx.NetworkXNoPath(f'No path between {source} and {target}.')

    forward_path_reversed = []
    cursor = meet_node
    while cursor is not None:
        forward_path_reversed.append(cursor)
        cursor = forward_preds[cursor]
    forward_path = list(reversed(forward_path_reversed))

    backward_cursor = backward_preds[meet_node]
    while backward_cursor is not None:
        forward_path.append(backward_cursor)
        backward_cursor = backward_preds[backward_cursor]
    return forward_path


def _set_simple_edge_weight_exact(
        adjacency: typing.Dict[int, typing.Dict[int, float]],
        node_u: int,
        node_v: int,
        edge_weight: float,
        only_if_lower: bool,
) -> None:
    """Add or update one simple undirected edge with NetworkX add_edge ordering semantics."""
    node_u_neighbors = adjacency.get(node_u)
    if node_u_neighbors is None:
        node_u_neighbors = {}
        adjacency[node_u] = node_u_neighbors
    node_v_neighbors = adjacency.get(node_v)
    if node_v_neighbors is None:
        node_v_neighbors = {}
        adjacency[node_v] = node_v_neighbors

    existing_weight = node_u_neighbors.get(node_v)
    if existing_weight is None:
        existing_weight = node_v_neighbors.get(node_u)
    if existing_weight is None:
        node_u_neighbors[node_v] = edge_weight
        node_v_neighbors[node_u] = edge_weight
    elif not only_if_lower or edge_weight < existing_weight:
        if node_v in node_u_neighbors:
            node_u_neighbors[node_v] = edge_weight
        if node_u in node_v_neighbors:
            node_v_neighbors[node_u] = edge_weight


def _iter_simple_graph_edges_exact(adjacency: typing.Dict[int, typing.Dict[int, float]]) -> typing.Iterator[typing.Tuple[int, int, float]]:
    """Iterate a simple undirected adjacency dict in NetworkX EdgeView order."""
    seen_nodes = set()
    for node_u, neighbors in adjacency.items():
        for node_v, edge_weight in neighbors.items():
            if node_v not in seen_nodes:
                yield node_u, node_v, edge_weight
        seen_nodes.add(node_u)


def _kruskal_edge_pairs_exact(adjacency: typing.Dict[int, typing.Dict[int, float]]) -> typing.List[typing.Tuple[int, int]]:
    """
    Return simple-graph Kruskal MST edge pairs in NetworkX minimum_spanning_edges order.

    Python's stable sort plus insertion-ordered dicts exactly preserve NetworkX's tie ordering
    when the adjacency dict itself was built in NetworkX add_edge insertion order.
    """
    weighted_edges = [
        (edge_weight, node_u, node_v)
        for node_u, node_v, edge_weight in _iter_simple_graph_edges_exact(adjacency)
    ]
    weighted_edges.sort(key=lambda edge: edge[0])

    parents: typing.Dict[int, int] = {}
    ranks: typing.Dict[int, int] = {}

    def find(node: int) -> int:
        parent = parents.setdefault(node, node)
        if parent != node:
            parents[node] = find(parent)
        return parents[node]

    result: typing.List[typing.Tuple[int, int]] = []
    for _, node_u, node_v in weighted_edges:
        root_u = find(node_u)
        root_v = find(node_v)
        if root_u == root_v:
            continue
        rank_u = ranks.get(root_u, 0)
        rank_v = ranks.get(root_v, 0)
        if rank_u < rank_v:
            parents[root_u] = root_v
        elif rank_u > rank_v:
            parents[root_v] = root_u
        else:
            parents[root_v] = root_u
            ranks[root_u] = rank_u + 1
        result.append((node_u, node_v))
    return result


def _build_weighted_adjacency_exact(graph: nx.Graph, weight: str = 'weight') -> typing.Tuple[typing.List[typing.Tuple[typing.Tuple[int, float], ...]], int]:
    node_count = max(graph.nodes) + 1
    weighted_adjacency: typing.List[typing.Tuple[typing.Tuple[int, float], ...]] = [tuple() for _ in range(node_count)]
    for node, neighbors in graph._adj.items():
        weighted_adjacency[node] = tuple(
            (neighbor, edge_data.get(weight, 1))
            for neighbor, edge_data in neighbors.items()
        )
    return weighted_adjacency, node_count


def _filter_weighted_adjacency_exact(
        weighted_adjacency_data: typing.Tuple[typing.List[typing.Tuple[typing.Tuple[int, float], ...]], int],
        component: typing.AbstractSet[int],
) -> typing.Tuple[typing.List[typing.Tuple[typing.Tuple[int, float], ...]], int]:
    weighted_adjacency, node_count = weighted_adjacency_data
    filtered: typing.List[typing.Tuple[typing.Tuple[int, float], ...]] = [tuple() for _ in range(node_count)]
    for node in component:
        filtered[node] = tuple(
            (neighbor, weight)
            for neighbor, weight in weighted_adjacency[node]
            if neighbor in component
        )
    return filtered, node_count


def _calculate_steiner_mst_edge_pairs_exact(
        weighted_adjacency_data: typing.Tuple[typing.List[typing.Tuple[typing.Tuple[int, float], ...]], int],
        terminal_nodes: typing.List[int],
        ordered_nodes: typing.Iterable[int],
        get_edge_weight: typing.Callable[[int, int], float],
) -> list[tuple[int, int]]:
    weighted_adjacency, node_count = weighted_adjacency_data
    distances, nearest_terminal = _nearest_terminal_dijkstra(weighted_adjacency, terminal_nodes, node_count)

    terminal_adjacency: typing.Dict[int, typing.Dict[int, float]] = {}
    # Match EdgeView iteration exactly (node insertion order, each undirected edge once)
    # without paying EdgeView/coreview wrapper overhead for every board edge. The terminal
    # adjacency insertion order likewise mirrors incremental nx.Graph.add_edge construction.
    edge_scan_seen_nodes = set()
    for node_u in ordered_nodes:
        for node_v, edge_weight in weighted_adjacency[node_u]:
            if node_v in edge_scan_seen_nodes:
                continue
            terminal_u = nearest_terminal[node_u]
            terminal_v = nearest_terminal[node_v]
            weight_here = distances[node_u] + edge_weight + distances[node_v]
            _set_simple_edge_weight_exact(terminal_adjacency, terminal_u, terminal_v, weight_here, only_if_lower=True)
        edge_scan_seen_nodes.add(node_u)

    steiner_edges_adjacency: typing.Dict[int, typing.Dict[int, float]] = {}
    for terminal_u, terminal_v in _kruskal_edge_pairs_exact(terminal_adjacency):
        # NetworkX uses bidirectional_dijkstra here; its equal-cost tie path differs from
        # multi_source_dijkstra, so the faster local search mirrors that exact implementation
        # rather than using a cut-down one-sided search.
        path = _bidirectional_dijkstra_path_undirected(weighted_adjacency, terminal_u, terminal_v)
        for node_u, node_v in itertools.pairwise(path):
            edge_weight = get_edge_weight(node_u, node_v)
            _set_simple_edge_weight_exact(steiner_edges_adjacency, node_u, node_v, edge_weight, only_if_lower=False)

    return _kruskal_edge_pairs_exact(steiner_edges_adjacency)


def _prune_nonterminal_leaves_from_mst_nodes(
        steiner_mst_edges: list[tuple[int, int]],
        terminal_nodes: typing.List[int],
) -> set[int]:
    """Return the exact node set left after the Mehlhorn nonterminal-leaf pruning loop."""
    steiner_adjacency: dict[int, set[int]] = {}
    for node_u, node_v in steiner_mst_edges:
        steiner_adjacency.setdefault(node_u, set()).add(node_v)
        steiner_adjacency.setdefault(node_v, set()).add(node_u)

    terminal_set = set(terminal_nodes)
    leaves = {
        node
        for node, neighbors in steiner_adjacency.items()
        if len(set(neighbors) - {node}) == 1
    }
    nonterminal_leaves = leaves - terminal_set
    while nonterminal_leaves:
        candidate_leaves = set.union(*(steiner_adjacency[node] for node in nonterminal_leaves))
        candidate_leaves -= nonterminal_leaves | terminal_set
        for leaf in nonterminal_leaves:
            for neighbor in steiner_adjacency[leaf]:
                steiner_adjacency[neighbor].discard(leaf)
            del steiner_adjacency[leaf]
        leaves = {
            node
            for node in candidate_leaves
            if node in steiner_adjacency and len(set(steiner_adjacency[node]) - {node}) == 1
        }
        nonterminal_leaves = leaves - terminal_set

    return set(steiner_adjacency)


def build_network_x_steiner_tree_from_weighted_adjacency(
        map: MapBase,
        weighted_adjacency_data: typing.Tuple[typing.List[typing.Tuple[typing.Tuple[int, float], ...]], int],
        ordered_nodes: typing.Iterable[int],
        edge_weights: dict[int, float],
        requiredTiles: typing.Iterable[Tile],
) -> typing.Set[Tile]:
    """Build the exact Mehlhorn reconnect tile set without materializing NetworkX graph objects."""
    start = time.perf_counter()
    terminalNodes = [t.tile_index for t in requiredTiles]
    steiner_mst_edges = _calculate_steiner_mst_edge_pairs_exact(
        weighted_adjacency_data,
        terminalNodes,
        ordered_nodes,
        lambda node_u, node_v: edge_weights[NetworkXHelpers.get_undirected_edge_key(node_u, node_v)])
    steiner_nodes = _prune_nonterminal_leaves_from_mst_nodes(steiner_mst_edges, terminalNodes)
    nextTime = time.perf_counter()
    logbook.info(f'steiner calc in {nextTime - start:.5f}s')
    start = nextTime
    includedNodes = {map.tiles_by_index[n] for n in steiner_nodes}
    nextTime = time.perf_counter()
    logbook.info(f'includedNodes in {nextTime - start:.5f}s')
    return includedNodes


def _mehlhorn_steiner_tree_fast(graph: nx.Graph, terminal_nodes: typing.List[int], weight: str = 'weight', weighted_adjacency_data: typing.Tuple[typing.List[typing.Tuple[typing.Tuple[int, float], ...]], int] | None = None) -> nx.Graph:
    """
    Exact-output specialization of NetworkX's Mehlhorn Steiner approximation.

    The algorithm and tie ordering mirror networkx.algorithms.approximation.steiner_tree
    for the simple undirected graphs gather uses, but skip constructing unused full
    multi-source paths and the never-indexed d1 tuple-key dictionary.
    """
    if weighted_adjacency_data is None:
        weighted_adjacency, node_count = _build_weighted_adjacency_exact(graph, weight)
    else:
        weighted_adjacency, node_count = weighted_adjacency_data
    steiner_mst_edges = _calculate_steiner_mst_edge_pairs_exact(
        (weighted_adjacency, node_count),
        terminal_nodes,
        graph._adj,
        lambda node_u, node_v: graph[node_u][node_v].get(weight, 1))
    steiner_tree = graph.edge_subgraph(steiner_mst_edges).copy()

    terminal_set = set(terminal_nodes)
    leaves = {node for node in steiner_tree if len(set(steiner_tree[node]) - {node}) == 1}
    nonterminal_leaves = leaves - terminal_set
    while nonterminal_leaves:
        candidate_leaves = set.union(*(set(steiner_tree[node]) for node in nonterminal_leaves))
        candidate_leaves -= nonterminal_leaves | terminal_set
        steiner_tree.remove_nodes_from(nonterminal_leaves)
        leaves = {node for node in candidate_leaves if len(set(steiner_tree[node]) - {node}) == 1}
        nonterminal_leaves = leaves - terminal_set

    return steiner_tree


def build_network_x_steiner_tree_from_arbitrary_nx_graph(map, g, requiredTiles, weighted_adjacency_data=None) -> typing.Set[Tile]:
    start = time.perf_counter()
    terminalNodes = [t.tile_index for t in requiredTiles]
    # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
    # the exact-output local Mehlhorn implementation avoids NetworkX's unused full-path
    # materialization on large midgame prune/reconnect passes.
    steinerTree: nx.Graph = _mehlhorn_steiner_tree_fast(g, terminal_nodes=terminalNodes, weighted_adjacency_data=weighted_adjacency_data)
    nextTime = time.perf_counter()
    logbook.info(f'steiner calc in {nextTime - start:.5f}s')
    start = nextTime
    includedNodes = {map.tiles_by_index[n] for n in steinerTree.nodes}
    nextTime = time.perf_counter()
    logbook.info(f'includedNodes in {nextTime - start:.5f}s')
    return includedNodes


def _build_pcst_tile_prize_matrix(
        map: MapBase,
        searchingPlayer: int,
        rootTiles: typing.Iterable[Tile],
        negativeTiles: TileSet | None,
        prioritizeCaptureHighArmyTiles: bool,
        skipTiles: TileSet | None,
        enemyArmyFactor: float = 0.1,
        enemyArmyLimit: int = 10,
        gatherMatrix: MapMatrixInterface[float] | None = None,
        captureMatrix: MapMatrixInterface[float] | None = None,
        tilesToHalf: TileSet | None = None,
        hintIncludeTiles: TileSet | None = None,
) -> typing.Tuple[MapMatrix[float], float, float, MapMatrix[float], float, float]:
    """
    Returns prizeMatrix, extraCostMatrix

    @param map:
    @param searchingPlayer:
    @param rootTiles:
    @param negativeTiles:
    @param prioritizeCaptureHighArmyTiles:
    @param skipTiles:
    @param enemyArmyFactor: if prioritizeCaptureHighArmyTiles is True, then the enemy tile army is multiplied by this number and added to prize, if the enemy army is under enemyArmyLimit. If prioritizeCaptureHighArmyTiles is false, the enemy tile army is multiplied by this and then added to the extra cost table.
    @param enemyArmyLimit: If an enemy tiles army is above this value, it will not affect the cost/prize matrices.
    @param gatherMatrix:
    @param captureMatrix:
    @param hintIncludeTiles: any tiles in here will be rewarded with a lower movement cost.
    @return:
    """

    tilePrizeMatrix = MapMatrix(map, 0.0)
    tileExtraCostMatrix = MapMatrix(map, 0.0)

    tCostRaw = tileExtraCostMatrix.raw
    tPrizeRaw = tilePrizeMatrix.raw

    capMatRaw = None
    if captureMatrix:
        capMatRaw = captureMatrix.raw

    gathMatRaw = None
    if gatherMatrix:
        gathMatRaw = gatherMatrix.raw

    if negativeTiles:
        for tile in map.iterate_tile_set(negativeTiles):
            tCostRaw[tile.tile_index] += 2.0
            tPrizeRaw[tile.tile_index] = -1.0

    if hintIncludeTiles:
        for tile in map.iterate_tile_set(hintIncludeTiles):
            # never extra-cost these, and make their cost hint lower than other nearby
            tCostRaw[tile.tile_index] = -1.0
            tPrizeRaw[tile.tile_index] += 0.5

    # root tiles have no value themselves, should always be included
    for tile in rootTiles:
        tPrizeRaw[tile.tile_index] += 1.0
        tCostRaw[tile.tile_index] = -1.0

    minCost = 1000000.0
    maxCost = -1000000.0
    minPrize = 1000000.0
    maxPrize = -1000000.0
    for tile in map.reachable_tiles:
        prize = tPrizeRaw[tile.tile_index]
        extraCost = tCostRaw[tile.tile_index]

        if negativeTiles is not None and tile in negativeTiles:
            prize = 0.0
        elif map.is_tile_on_team_with(tile, searchingPlayer):
            prize = float(tile.army)
            if gathMatRaw:
                prize += gathMatRaw[tile.tile_index]
        else:
            if tile.army >= -1:
                if not prioritizeCaptureHighArmyTiles:
                    extraCost = tile.army * enemyArmyFactor
                    if capMatRaw and tile.army < enemyArmyLimit:
                        capVal = capMatRaw[tile.tile_index]
                        prize = capVal
                else:
                    if capMatRaw and tile.army < enemyArmyLimit:
                        prize = float(tile.army) * enemyArmyFactor
                        capVal = capMatRaw[tile.tile_index]
                        prize += capVal

        minCost = min(extraCost, minCost)
        minPrize = min(prize, minPrize)
        maxCost = max(extraCost, maxCost)
        maxPrize = max(prize, maxPrize)
        tPrizeRaw[tile.tile_index] = prize
        tCostRaw[tile.tile_index] = extraCost

    if tilesToHalf is not None:
        for tile in map.iterate_tile_set(tilesToHalf):
            tPrizeRaw[tile.tile_index] /= 2.0

    return tilePrizeMatrix, minPrize, maxPrize, tileExtraCostMatrix, minCost, maxCost


def get_prize_collecting_gather_mapmatrix_single_iteration(
        map: MapBase,
        valueMatrix: MapMatrixInterface[float],
        baselineValuePerTurn,
        searchingPlayer=-2,
        # armyCutoff = 2.0,
        rootTiles: typing.List[Tile] | None = None,
        mustInclude: typing.Set[Tile] | None = None,
        negativeTiles: TileSet | None = None,
        skipTiles: TileSet | None = None,
) -> typing.Set[Tile] | None:
    """
    """

    prizes = valueMatrix.copy()
    if mustInclude:
        for t in mustInclude:
            prizes.raw[t.tile_index] += 150

    tIdxs = _pcst_iteration_internal(
        map,
        costBasis=max(0, baselineValuePerTurn - 1),
        tilePrizeMatrix=prizes,
        tileExtraCostMatrix=None,
        skipTiles=skipTiles,
        prizeOffset=0,
        rootTiles=rootTiles,
        fastMode=False,
    )

    return {map.tiles_by_index[t] for t in tIdxs}


def get_prize_collecting_gather_mapmatrix(
        map: MapBase,
        searchingPlayer=-2,
        # armyCutoff = 2.0,
        targetTurns = -1,
        maxTurns: int | None = None,
        gatherMatrix: MapMatrixInterface[float] | None = None,
        captureMatrix: MapMatrixInterface[float] | None = None,
        rootTiles: typing.Iterable[Tile] | None = None,
        negativeTiles: TileSet | None = None,
        prioritizeCaptureHighArmyTiles: bool = False,
        skipTiles: TileSet | None = None,
        hintIncludeTiles: TileSet | None = None,
        tilesToHalf: TileSet | None = None,
        sameResultCutoff = 5,
        enemyArmyCostFactor = 0.1,
        enemyArmyLimit: int = 10,
        timeLimit: float = 0.2
) -> typing.List[Tile] | None:
    """
    """

    start = time.perf_counter()

    tilePrizeMatrix, minPrize, maxPrize, tileExtraCostMatrix, minCost, maxCost = _build_pcst_tile_prize_matrix(
        map=map,
        searchingPlayer=searchingPlayer,
        rootTiles=rootTiles,
        negativeTiles=negativeTiles,
        prioritizeCaptureHighArmyTiles=prioritizeCaptureHighArmyTiles,
        skipTiles=skipTiles,
        enemyArmyFactor=enemyArmyCostFactor,
        enemyArmyLimit=enemyArmyLimit,
        gatherMatrix=gatherMatrix,
        captureMatrix=captureMatrix,
        tilesToHalf=tilesToHalf,
        hintIncludeTiles=hintIncludeTiles,
    )

    bestResult = _pcst_gradient_search(
        map,
        sameResultCutoff,
        targetTurns,
        rootTiles,
        costIterations=5,
        prizeIterations=4,
        minPrizeAvailable=minPrize,
        maxPrizeAvailable=maxPrize,
        minCost=minCost,
        maxCost=maxCost,
        tilePrizeMatrix=tilePrizeMatrix,
        tileExtraCostMatrix=tileExtraCostMatrix,
        cutoffTime=time.perf_counter() + timeLimit,
        skipTiles=skipTiles,
        maxTurns=maxTurns,
    )

    # bestResult = _pcst_gradient_quadrant_search(
    #     map,
    #     sameResultCutoff,
    #     targetTurns,
    #     rootTiles,
    #     iterations=7,
    #     tilePrizeMatrix=tilePrizeMatrix,
    #     tileExtraCostMatrix=tileExtraCostMatrix,
    #     cutoffTime=time.perf_counter() + timeLimit,
    #     skipTiles=skipTiles,
    #     maxTurns=maxTurns,
    # )

    if bestResult is not None:
        outTiles = [map.get_tile_by_tile_index(v) for v in bestResult]
        logbook.info(f'pcst iterative took {time.perf_counter() - start:.5f}s, output {len(outTiles) - len(rootTiles)} turns {len(bestResult)} nodes (target {targetTurns})')
        return outTiles
    else:
        logbook.info(f'pcst iterative took {time.perf_counter() - start:.5f}s, output None.')
        return None


def _pcst_gradient_search(
        map,
        sameResultCutoff,
        targetTurns,
        rootTiles: typing.List[Tile] | None,
        costIterations: int,
        prizeIterations: int,
        minPrizeAvailable: float,
        maxPrizeAvailable: float,
        minCost: float,
        maxCost: float,
        tilePrizeMatrix: MapMatrixInterface[float],
        tileExtraCostMatrix: MapMatrixInterface[float],
        cutoffTime: float | None = None,
        skipTiles: TileSet | None = None,
        maxTurns: int | None = None,
) -> typing.List[int] | None:
    start = time.perf_counter()
    lastCount = -1000
    bestResult = None
    bestDiff = 100000
    sameResultCount = 0
    bestMin = 0.0
    bestMax = 200.0
    costIters = 0
    lastDiffRaw = -1

    targetNodeCount = targetTurns + len(rootTiles)
    maxNodes = 2000
    if maxTurns is not None:
        maxNodes = maxTurns + len(rootTiles)

    rootCount = 0
    if rootTiles:
        rootCount = len(rootTiles)

    curPrizeIterLimit = 3
    costCutoffsToTry = [0.5, 1.0, 2.0, 8.0, 32.0, 128.0]
    if map.cols * map.rows > 1000:
        costCutoffsToTry = [0.5, 2.0, 32.0, 128.0]
    if map.cols * map.rows > 2000:
        curPrizeIterLimit = 2
        costCutoffsToTry = [0.5, 2.0, 128.0]
    results = []

    prevCutoff = None
    bestPrev = 0.0
    bestNext = costCutoffsToTry[-1]
    wasMax = False
    for initialCostCutoff in costCutoffsToTry:
        actualCutoff = initialCostCutoff - 1.0
        if actualCutoff < -minCost:
            continue

        costIters += 1
        prizeMax, prizeMin, vertices = _pcst_gradient_descent_prize_basis(
            map,
            targetNodeCount=targetNodeCount,
            # maxNodeCount=maxNodes,  # if we limit this by max nodes, then it will make the algo thing we're always undershooting instead of understanding we overshot.
            minPrizeAvailable=minPrizeAvailable,
            maxPrizeAvailable=maxPrizeAvailable,
            costCutoff=initialCostCutoff,
            iterationLimit=curPrizeIterLimit,
            sameResultCutoff=sameResultCutoff,
            rootTiles=rootTiles,
            skipTiles=skipTiles,
            tilePrizeMatrix=tilePrizeMatrix,
            tileExtraCostMatrix=tileExtraCostMatrix,
        )
        vCount = 0 - targetNodeCount
        if vertices is not None:
            vCount = len(vertices)
        elif bestPrev != 0.0:
            logbook.info(f'  bypassing remaining initial as we passed useful costs with cost attempt at {initialCostCutoff:.5f} output {vCount} nodes (target {targetNodeCount}, prizeMin {prizeMin:.5f}, prizeMax {prizeMax:.5f})')
            bestNext = min(bestNext, initialCostCutoff)

        logbook.info(f'  cost attempt at {initialCostCutoff:.5f} output {vCount} nodes (target {targetNodeCount}, prizeMin {prizeMin:.5f}, prizeMax {prizeMax:.5f})')

        newDiff = vCount - targetNodeCount

        if wasMax:
            wasMax = False
            bestNext = initialCostCutoff

        lastCount = vCount
        absNewDiff = abs(newDiff)
        if absNewDiff <= bestDiff and 1 < vCount <= maxNodes:
            if prevCutoff is not None:
                bestPrev = prevCutoff
            wasMax = True
            bestDiff = absNewDiff
            bestResult = vertices
            logbook.info(f'  --cost attempt NEW BEST {initialCostCutoff:.5f} output {vCount} nodes (target {targetNodeCount}, prizeMin {prizeMin:.5f}, prizeMax {prizeMax:.5f})')

        lastDiffRaw = newDiff

        if cutoffTime is not None and time.perf_counter() > cutoffTime - 0.001:
            logbook.info(f'  cost attempt BREAKING EARLY')
            break
        prevCutoff = initialCostCutoff

    logbook.info(f'  cost INITIAL RESULTS {time.perf_counter() - start:.4f}s in: min {bestPrev:.2f} max {bestNext:.2f}')

    minCutoff = bestPrev
    maxCutoff = bestNext
    nextCutoff = (bestPrev + bestNext) / 2

    leniencyFactor = 0.6
    leniencyFactor = 1.0
    leniencyScaler = 0.1
    costIters = 0
    while (sameResultCount != sameResultCutoff or costIters < 10) and costIters < costIterations:
        costIters += 1

        # vertices = _pcst_iteration_internal(map, searchingPlayer, toTile, nextCutoff, enemyArmyCostFactor, gatherMatrix, captureMatrix)
        curPrizeIterLimit = max(2, prizeIterations - (costIterations - costIters) // 2)
        prizeMax, prizeMin, vertices = _pcst_gradient_descent_prize_basis(
            map,
            targetNodeCount=targetNodeCount,
            # maxNodeCount=maxNodes,  # if we limit this by max nodes, then it will make the algo thing we're always undershooting instead of understanding we overshot.
            costCutoff=nextCutoff,
            minPrizeAvailable=minPrizeAvailable,
            maxPrizeAvailable=maxPrizeAvailable,
            iterationLimit=curPrizeIterLimit,
            sameResultCutoff=sameResultCutoff,
            rootTiles=rootTiles,
            skipTiles=skipTiles,
            tilePrizeMatrix=tilePrizeMatrix,
            tileExtraCostMatrix=tileExtraCostMatrix,
        )
        vCount = 0 - targetNodeCount
        if vertices is not None:
            vCount = len(vertices)

        logbook.info(f'  cost attempt at {nextCutoff:.5f} output {vCount} nodes (target {targetNodeCount}, min {minCutoff:.5f}, max {maxCutoff:.5f}, prizeMin {prizeMin:.5f}, prizeMax {prizeMax:.5f})')

        newDiff = vCount - targetNodeCount
        # if newDiff > 2:
        #     # because the algo is not exact, adjust the cutoff a bit more leniently
        #     minCutoff = minCutoff + (nextCutoff - minCutoff) * 0.8
        # elif newDiff < -2:
        #     # because the algo is not exact, adjust the cutoff a bit more leniently
        #     maxCutoff = maxCutoff - (maxCutoff - nextCutoff) * 0.8

        if newDiff > 0:
            # because the algo is not exact, adjust the cutoff a bit more leniently
            minCutoff = minCutoff + (nextCutoff - minCutoff) * leniencyFactor
        elif newDiff < 0:
            # because the algo is not exact, adjust the cutoff a bit more leniently
            maxCutoff = maxCutoff - (maxCutoff - nextCutoff) * leniencyFactor
        else:
            minCutoff = minCutoff + (nextCutoff - minCutoff) * (leniencyFactor - 0.2)
            maxCutoff = maxCutoff - (maxCutoff - nextCutoff) * (leniencyFactor - 0.2)

        if vCount != lastCount:
            sameResultCount = 0
        else:
            sameResultCount += 1

        nextCutoff = (maxCutoff + minCutoff) / 2

        lastCount = vCount
        absNewDiff = abs(newDiff)
        if absNewDiff <= bestDiff and 1 < vCount <= maxNodes:
            if bestMin < minCutoff and lastDiffRaw < newDiff:
                bestMin = minCutoff
            if bestMax > maxCutoff and lastDiffRaw > newDiff:
                bestMax = maxCutoff
            bestDiff = absNewDiff
            bestResult = vertices

        lastDiffRaw = newDiff

        if cutoffTime is not None and time.perf_counter() > cutoffTime - 0.001:
            logbook.info(f'  cost attempt BREAKING EARLY')
            break

        leniencyFactor = min(1.0, leniencyFactor + leniencyScaler)

    bestCount = 0-targetNodeCount
    if bestResult is not None:
        bestCount = len(bestResult)

    logbook.info(f'pcst cost cutoff took {time.perf_counter() - start:.5f}s, output {bestCount - rootCount} turns, {bestCount} nodes. (bestMin {bestMin:.4f}, bestMax {bestMax:.4f})')

    return bestResult


def _adjust_weights(minVal: float, midVal: float, maxVal: float, bestVals: typing.Set[float], leniencyFactor: float, bestVal: float, varName: str, force: bool = False) -> typing.Tuple[float, float, float, bool]:
    changed = False
    if midVal not in bestVals:
        if maxVal not in bestVals:
            logbook.info(f'mid{varName} out, max{varName} out')
            maxVal = maxVal - (maxVal - midVal) * leniencyFactor
            changed = True
        elif minVal not in bestVals:
            logbook.info(f'mid{varName} out, min{varName} out')
            minVal = minVal + (midVal - minVal) * leniencyFactor
            changed = True
        else:
            if not force:
                logbook.info(f'WTF mid{varName} WASNT IN BEST BUT MAX AND MIN BOTH WERE?? NOT ADJUSTING')
            else:
                logbook.info(f'WTF mid{varName} WASNT IN BEST BUT MAX AND MIN BOTH WERE?? Adjusting slightly')
                minVal = minVal + (bestVal - minVal) * 0.3
                maxVal = maxVal - (maxVal - bestVal) * 0.3
                changed = True
    else:
        if maxVal not in bestVals and minVal not in bestVals:
            logbook.info(f'mid{varName} in, max{varName} and min{varName} out')
            maxVal = maxVal - (maxVal - midVal) * leniencyFactor
            minVal = minVal + (midVal - minVal) * leniencyFactor
            changed = True
        elif maxVal not in bestVals:
            logbook.info(f'mid{varName} in, max{varName} out')
            maxVal = maxVal - (maxVal - midVal) * leniencyFactor
            changed = True
        elif minVal not in bestVals:
            logbook.info(f'mid{varName} in, min{varName} out')
            minVal = minVal + (midVal - minVal) * leniencyFactor
            changed = True
        else:
            if not force:
                logbook.info(f'EVERYTHING was in best{varName}s...? WTF? Skipping')
            else:
                logbook.info(f'EVERYTHING was in best{varName}s...? WTF? Using JUST best {varName} {bestVal:.4f}.')
                minVal = minVal + (bestVal - minVal) * 0.3
                maxVal = maxVal - (maxVal - bestVal) * 0.3
                changed = True

    midVal = (minVal + maxVal) / 2

    return minVal, midVal, maxVal, changed


def _pcst_gradient_quadrant_search(
        map,
        sameResultCutoff,
        targetTurns,
        rootTiles: typing.List[Tile] | None,
        iterations: int,
        tilePrizeMatrix: MapMatrixInterface[float],
        tileExtraCostMatrix: MapMatrixInterface[float],
        cutoffTime: float | None = None,
        skipTiles: TileSet | None = None,
        maxTurns: int | None = None,
        exactTurnsLeeway: int = 0
) -> typing.List[int] | None:
    minPrize = -150
    maxPrize = 20
    minCost = -1.0
    maxCost = 100.0

    midPrize = -1
    midCost = 20

    start = time.perf_counter()
    lastCount = -1000
    bestResult = None
    bestDiff = 100000
    bestValue = -1000
    sameResultCount = 0
    lastDiffRaw = -1

    targetNodeCount = targetTurns + len(rootTiles)
    maxNodes = 2000
    if maxTurns is not None:
        maxNodes = maxTurns + len(rootTiles)

    rootCount = 0
    if rootTiles:
        rootCount = len(rootTiles)

    # each iteration checks the 4 corners and the middle and then we shift away from the worst performers.

    creep = 0.06

    leniencyFactor = 0.9
    # leniencyFactor = 1.0
    leniencyScaler = -0.07
    curIter = 0
    cache = {}
    # changeSeed = 13
    while curIter < iterations: #(sameResultCount != sameResultCutoff or curIter < 10) and
        curIter += 1

        costsToCheck = [minCost, midCost, maxCost]
        prizesToCheck = [minPrize, midPrize, maxPrize]

        rawOutput = [[-1000 for j in range(len(prizesToCheck))] for i in range(len(costsToCheck))]
        absoluteOutput = [[-1000 for j in range(len(prizesToCheck))] for i in range(len(costsToCheck))]
        verticesOutput = [[-1000 for j in range(len(prizesToCheck))] for i in range(len(costsToCheck))]
        for i, costCutoff in enumerate(costsToCheck):
            for j, prizeCutoff in enumerate(prizesToCheck):
                vertices = cache.get((costCutoff, prizeCutoff), None)
                if vertices is None:
                    vertices = _pcst_iteration_internal(
                        map,
                        costBasis=costCutoff,
                        tilePrizeMatrix=tilePrizeMatrix,
                        tileExtraCostMatrix=tileExtraCostMatrix,
                        prizeOffset=prizeCutoff,
                        rootTiles=rootTiles,
                        skipTiles=skipTiles)
                    cache[(costCutoff, prizeCutoff)] = vertices

                numV = -1000
                if vertices is not None:
                    numV = len(vertices)

                # logbook.info(f'  cost {costCutoff:.5f} prize {prizeCutoff:.5f} output {numV} nodes (target {targetNodeCount})')

                if numV <= rootCount:
                    numV = -1000

                diff = numV - targetNodeCount
                absNewDiff = abs(diff)
                if diff > 0 and maxNodes < numV:
                    absNewDiff += 10
                rawOutput[i][j] = diff
                absoluteOutput[i][j] = absNewDiff
                verticesOutput[i][j] = vertices
                if absNewDiff <= bestDiff and 1 < numV <= maxNodes:
                    value = 0.0
                    for tIdx in vertices:
                        value += tilePrizeMatrix.raw[tIdx]

                    valFactored = value / (absNewDiff + exactTurnsLeeway + 1)
                    if valFactored >= bestValue or absNewDiff < bestDiff:
                        bestDiff = absNewDiff
                        bestResult = vertices
                        bestValue = valFactored
                        logbook.info(f'bestResult updated to val {bestValue:.3f} turns {len(vertices) - len(rootTiles)}')

        # sum each row and each column and compute the average?
        # shift away from columns / rows that all produce bad values?
        minHeap = []
        for i, col in enumerate(absoluteOutput):
            for j, absDiff in enumerate(col):
                heapq.heappush(minHeap, (absDiff, (i, j), rawOutput[i][j]))

        vals = []
        last = -1
        while minHeap:
            vals.append(heapq.heappop(minHeap))

        # see what the best 4 of the 9 are a mix of.
        bestCosts = set()
        bestPrizes = set()

        bestAbsDiff, (i, j), rawDiff = vals[0]
        logbook.info(f'best abs diff was {bestAbsDiff}')
        bestCost = costsToCheck[i]
        bestPrize = prizesToCheck[j]
        secondBestAbsDiff, (i, j), rawDiff = vals[1]
        secondBestCost = costsToCheck[i]
        secondBestPrize = prizesToCheck[j]

        cutoffPoint = 3

        cutoffAbsDiff, (i, j), rawDiff = vals[cutoffPoint]
        if cutoffAbsDiff == bestAbsDiff:
            cutoffAbsDiff += 1

        if cutoffAbsDiff > secondBestAbsDiff:
            cutoffAbsDiff = min(cutoffAbsDiff, (secondBestAbsDiff * 1.2) + 2)

        header = f'prize      {str(f"{costsToCheck[0]:.4f}").rjust(8)} {str(f"{costsToCheck[1]:.4f}").rjust(8)} {str(f"{costsToCheck[2]:.4f}").rjust(8)} cost'
        r1 = f'{str(f"{prizesToCheck[0]:.4f}").rjust(10)} {str(absoluteOutput[0][0]).rjust(8)} {str(absoluteOutput[1][0]).rjust(8)} {str(absoluteOutput[2][0]).rjust(8)}'
        r2 = f'{str(f"{prizesToCheck[1]:.4f}").rjust(10)} {str(absoluteOutput[0][1]).rjust(8)} {str(absoluteOutput[1][1]).rjust(8)} {str(absoluteOutput[2][1]).rjust(8)}'
        r3 = f'{str(f"{prizesToCheck[2]:.4f}").rjust(10)} {str(absoluteOutput[0][2]).rjust(8)} {str(absoluteOutput[1][2]).rjust(8)} {str(absoluteOutput[2][2]).rjust(8)}'
        logbook.info(f'iter {curIter} results:\r\n{header}\r\n{r1}\r\n{r2}\r\n{r3}')

        # pull anything else out with the same value, so we dont leave things out of 'best' due to tiebreaks.
        for i, val in enumerate(vals):
            absDiff, (i, j), rawDiff = val
            if absDiff >= cutoffAbsDiff:
                break

            cost = costsToCheck[i]
            prize = prizesToCheck[j]
            bestCosts.add(cost)
            bestPrizes.add(prize)
            logbook.info(f'popped val {absDiff} cost {cost:.5f} prize {prize:.5f}')

        preMinMaxLine = f'OLD: minCost {minCost:.3f} maxCost {maxCost:.3f} minPrize {minPrize:.3f} maxPrize {maxPrize:.3f}'

        minCost, midCost, maxCost, changedCost = _adjust_weights(minCost, midCost, maxCost, bestCosts, leniencyFactor, bestCost, varName='Cost')
        minPrize, midPrize, maxPrize, changedPrize = _adjust_weights(minPrize, midPrize, maxPrize, bestPrizes, leniencyFactor, bestPrize, varName='Prize')

        if not changedCost and not changedPrize:
            if curIter & 1 == 0:
                minCost, midCost, maxCost, changedCost = _adjust_weights(minCost, midCost, maxCost, bestCosts, leniencyFactor, bestCost, varName='Cost', force=True)
                if not changedCost:
                    minPrize, midPrize, maxPrize, changedPrize = _adjust_weights(minPrize, midPrize, maxPrize, bestPrizes, leniencyFactor, bestPrize, varName='Prize', force=True)
            else:
                minPrize, midPrize, maxPrize, changedPrize = _adjust_weights(minPrize, midPrize, maxPrize, bestPrizes, leniencyFactor, bestPrize, varName='Prize', force=True)
                if not changedPrize:
                    minCost, midCost, maxCost, changedCost = _adjust_weights(minCost, midCost, maxCost, bestCosts, leniencyFactor, bestCost, varName='Cost', force=True)

        if curIter & 1 == 0:
            minCost -= (maxCost - minCost) * creep
            minPrize -= (maxPrize - minPrize) * creep
        else:
            maxCost += (maxCost - minCost) * creep
            maxPrize += (maxPrize - minPrize) * creep

        postMinMaxLine = f'NEW: minCost {minCost:.3f} maxCost {maxCost:.3f} minPrize {minPrize:.3f} maxPrize {maxPrize:.3f}'

        logbook.info(f'\r\n{preMinMaxLine}\r\n{postMinMaxLine}\r\ntaken {time.perf_counter() - start:.5f}s so far')

        # logbook.info(f'  cost attempt at {nextCutoff:.5f} output {vCount} nodes (target {targetNodeCount}, min {minCutoff:.5f}, max {maxCutoff:.5f}, prizeMin {prizeMin:.5f}, prizeMax {prizeMax:.5f})')
        if cutoffTime is not None and time.perf_counter() > cutoffTime - 0.001:
            logbook.info(f'  cost attempt BREAKING EARLY')
            break

        leniencyFactor = max(0.4, min(1.1, leniencyFactor + leniencyScaler))

        if not changedCost and not changedPrize:
            logbook.info(f'pcst quadrant breaking early because no changes made to min/maxes')
            break

    bestCount = 0-targetNodeCount
    if bestResult is not None:
        bestCount = len(bestResult)

    logbook.info(f'pcst cost cutoff took {time.perf_counter() - start:.5f}s, output {bestCount - rootCount} turns, {bestCount} nodes.')

    return bestResult


def _pcst_gradient_descent_prize_basis(
        map,
        targetNodeCount,
        costCutoff,
        iterationLimit,
        sameResultCutoff,
        minPrizeAvailable: float,
        maxPrizeAvailable: float,
        tilePrizeMatrix: MapMatrixInterface[float],
        tileExtraCostMatrix: MapMatrixInterface[float],
        rootTiles: typing.List[Tile] | None,
        skipTiles: TileSet | None = None,
) -> typing.Tuple[int, int, typing.List[int] | None]:
    lastCount = -1000
    minCutoff = -maxPrizeAvailable
    maxCutoff = 0.0
    bestResult = None
    bestDiff = 100000
    nextCutoff = -1.0
    sameResultCount = 0
    bestMax = 100.0
    bestMin = -100
    iters = 0
    lastDiffRaw = -1
    leniencyFactor = 1.0 - max(0, iterationLimit - 3) * 0.15
    leniencyScaler = 0.1
    rootLen = len(rootTiles)
    while (sameResultCount != sameResultCutoff or iters < 10) and iters < iterationLimit:
        iters += 1

        vertices = _pcst_iteration_internal(
            map,
            costBasis=costCutoff,
            tilePrizeMatrix=tilePrizeMatrix,
            tileExtraCostMatrix=tileExtraCostMatrix,
            prizeOffset=nextCutoff,
            rootTiles=rootTiles,
            skipTiles=skipTiles)

        vCount = -1000
        if len(vertices) > rootLen:
            vCount = len(vertices)

        logbook.info(f'     prize attempt at {nextCutoff:.5f} output {vCount} nodes (target {targetNodeCount}, min {minCutoff:.5f}, max {maxCutoff:.5f}, cost cutoff {costCutoff:.5f})')

        newDiff = vCount - targetNodeCount
        if newDiff < 0:
            # because the algo is not exact, adjust the cutoff a bit more leniently
            minCutoff = minCutoff + (nextCutoff - minCutoff) * leniencyFactor
        else:
            # because the algo is not exact, adjust the cutoff a bit more leniently
            maxCutoff = maxCutoff - (maxCutoff - nextCutoff) * leniencyFactor

        if vCount != lastCount:
            sameResultCount = 0
        else:
            sameResultCount += 1

        nextCutoff = (maxCutoff + minCutoff) / 2

        lastCount = vCount
        absNewDiff = abs(newDiff)
        if absNewDiff <= bestDiff and vCount > rootLen:
            if bestMin < minCutoff and lastDiffRaw < newDiff:
                bestMin = minCutoff
            if bestMax > maxCutoff and lastDiffRaw > newDiff:
                bestMax = maxCutoff
            bestDiff = absNewDiff
            bestResult = vertices

        lastDiffRaw = newDiff
        if targetNodeCount == -1:
            break

        # leniencyFactor = min(1.0, leniencyFactor + leniencyScaler)
        leniencyFactor = min(1.0, leniencyFactor + leniencyScaler)

    return bestMax, bestMin, bestResult


def _pcst_iteration_internal(
        map: MapBase,
        costBasis: float,
        tilePrizeMatrix: MapMatrixInterface[float],
        tileExtraCostMatrix: MapMatrixInterface[float] | None = None,
        skipTiles: TileSet | None = None,
        prizeOffset: float = 0.0,
        rootTiles: typing.List[Tile] | None = None,
        fastMode: bool = False
) -> typing.List[int]:
    """
    THIS IS THE FULL DOCS FROM GITHUB, DONT LOOK FOR BETTER DOCS.
    The pcst_fast package contains the following function:

    vertices, edges = pcst_fast(edges, prizes, costs, root, num_clusters, pruning, verbosity_level)
    The parameters are:

    edges: a 2D int64 array. Each row (of length 2) specifies an undirected edge in the input graph. The nodes are labeled 0 to n-1, where n is the number of nodes.
    prizes: the node prizes as a 1D float64 array.
    costs: the edge costs as a 1D float64 array.
    root: the root note for rooted PCST. For the unrooted variant, this parameter should be -1.
    num_clusters: the number of connected components in the output.
    pruning: a string value indicating the pruning method. Possible values are 'none', 'simple', 'gw', and 'strong' (all literals are case-insensitive). 'none' and 'simple' return intermediate stages of the algorithm and do not have approximation guarantees. They are only intended for development. The standard GW pruning method is 'gw', which is also the default. 'strong' uses "strong pruning", which was introduced in [JMP00]. It has the same theoretical guarantees as GW pruning but better empirical performance in some cases. For the PCSF problem, the output of strong pruning is at least as good as the output of GW pruning.
    verbosity_level: an integer indicating how much debug output the function should produce.
    The output variables are:

    vertices: the vertices in the solution as a 1D int64 array.
    edges: the edges in the output as a 1D int64 array. The list contains indices into the list of edges passed into the function.
    """

    edges = []
    """ edges: a 2D int64 array. Each row (of length 2) specifies an undirected edge in the input graph. The nodes are labeled 0 to n-1, where n is the number of nodes."""

    prizes = []
    """ prizes: the node prizes as a 1D float64 array."""

    costs = []
    """ costs: the edge costs as a 1D float64 array."""

    root = -1  # or a node # if we want to root somewhere specific
    if rootTiles:
        root = next(iter(rootTiles)).tile_index
    """ root: the root note for rooted PCST. For the unrooted variant, this parameter should be -1."""

    num_clusters = 1  # we want exactly one subtree...?
    """ num_clusters: the number of connected components in the output."""

    pruning = 'strong'
    if fastMode:
        pruning = 'gw'
    """ pruning: a string value indicating the pruning method.
        Possible values are 'none', 'simple', 'gw', and 'strong' (all literals are case-insensitive).
        'none' and 'simple' return intermediate stages of the algorithm and do not have approximation guarantees. They are only intended for development.
        The standard GW pruning method is 'gw', which is also the default.
        'strong' uses "strong pruning", which was introduced in [JMP00]. It has the same theoretical guarantees as GW pruning but better empirical performance in some cases.
        For the PCSF problem, the output of strong pruning is at least as good as the output of GW pruning."""

    verbosity_level = 0
    # we scale negatives into the 2 range, i picked it arbitrarily
    scaleNegativesBelow = 2
    costBasis += scaleNegativesBelow
    """ verbosity_level: an integer indicating how much debug output the function should produce."""
    tPrizeRaw = tilePrizeMatrix.raw
    tCostRaw = None if tileExtraCostMatrix is None else tileExtraCostMatrix.raw
    obstacleRoots = {tile for tile in (rootTiles or ()) if tile.isObstacle and tile.isPathable}

    for tileIndex, tile in enumerate(map.tiles_by_index):
        prize = tPrizeRaw[tileIndex]
        extraCost = tCostRaw[tileIndex] if tCostRaw is not None else 0.0
        # if tile.army > 1 or not map.is_tile_friendly(tile):
        prize += prizeOffset
        if tile.player == -1 and tile.army < 0:
            prize = 0

        # prizes.append(max(0.0, prize))
        if prize < scaleNegativesBelow:
            prize = scaleNegativesBelow / ((scaleNegativesBelow + 1) - prize)
        prizes.append(prize)
        if tile.isObstacle and tile not in obstacleRoots:
            continue

        if skipTiles is not None and tile in skipTiles and tile not in obstacleRoots:
            continue

        right = map.GetTileModifierSafe(tile.x + 1, tile.y)
        down = map.GetTileModifierSafe(tile.x, tile.y + 1)
        # UnitTests.test_GatherMaxSetDirection.GatherMaxSetDirectionTests.test_explicit_obstacle_root_is_retained_without_crossing_other_city
        # covers explicit costly-neutral destinations: admit only those obstacle roots as terminal nodes,
        # never connect two obstacles to each other, and do not let skipTiles remove an explicitly seeded root.
        if right and (not right.isObstacle or right in obstacleRoots) and (not tile.isObstacle or not right.isObstacle):
            if skipTiles is None or right not in skipTiles or right in obstacleRoots:
                edges.append([tileIndex, right.tile_index])
                cost = costBasis + extraCost
                costs.append(max(0.0, cost))
            # logbook.info(f'prize {prize:.3f} for {tile}<->{right}  cost {cost:.3f}')

        if down and (not down.isObstacle or down in obstacleRoots) and (not tile.isObstacle or not down.isObstacle):
            if skipTiles is None or down not in skipTiles or down in obstacleRoots:
                edges.append([tileIndex, down.tile_index])
                cost = costBasis + extraCost
                costs.append(max(0.0, cost))
            # logbook.info(f'prize {prize:.3f} for {tile}<->{down}  cost {cost:.3f}')

    # all rootnodes are implicitly connected by a 0 cost edge so that we can gather to all of them without them ACTUALLY being connected
    last = None
    for t in rootTiles or ():
        if last is not None:
            edges.append([t.tile_index, last.tile_index])
            cost = 0
            costs.append(max(0.0, cost))
        last = t

    vertices, edges = pcst_fast(edges, prizes, costs, root, num_clusters, pruning, verbosity_level)

    return vertices
