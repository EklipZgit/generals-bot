from __future__ import  annotations

import heapq
import itertools
import time
import typing

import logbook
import networkx
import networkx as nx

import DebugHelper
import SearchUtils
from Algorithms import TravelingSalesmanUtils
from Interfaces import TileSet, MapMatrixInterface
from MapMatrix import MapMatrix
from Path import Path
from base.client.map import MapBase
from base.client.tile import Tile
from itertools import permutations
from itertools import combinations


def _is_uncertain_city_wall(map: MapBase, tile: Tile) -> bool:
    """
    Tests/test_AllIn.py::AllInTests.test_should_all_in_along_short_top_path_instead_of_long_bottom_flank:
    undiscovered predicted cities are walls for WRP routing — their real garrison is unknown, and a
    committed all-in that paths through one breaks when the fog-city defense outgrows the route's
    move-legality check (turn-450 repro: the committed route broke on predicted enemy city 14,9).
    Walled/low-cost city games exempt undiscovered tiles since every wall tile is a city by design.
    """
    return (tile.isCity
            and not tile.discovered
            and not map.is_walled_city_game
            and not map.is_low_cost_city_game)


def get_watchman_path(map: MapBase, startTile: Tile, toDiscover: typing.Iterable[Tile], timeLimit: float = 1000.0, initialArmy: int = -1, target_weights: dict[int, float] | None = None, blocked_tile_indexes: frozenset[int] = frozenset()) -> Path | None:
    """
    Will be updated with more efficient algorithms in future. Currently an optimized A* approach that searches
     tile by tile but compares against the frontier watchers of the disjoint pivot nodes that are at the extremes of the hunted territory.
    @param map:
    @param startTile:
    @param toDiscover:
    @param timeLimit:
    @param initialArmy: the amount of army used for the watchman path routing (will deprioritize paths that end up with sub-zero army).
    @param target_weights: optional tile_index -> priority weight (e.g. general-emergence value) that
    makes the solver prefer routes revealing high-weight targets early rather than purely minimizing
    turns+combat coverage order.
    @return:
    """
    if startTile.tile_index in blocked_tile_indexes:
        return None
    if initialArmy == -1:
        initialArmy = startTile.army
    startTime = time.perf_counter()
    # Tests/test_AllIn.py::AllInTests.test_process_wrp_job_converts_tile_indexes:
    # reserved tiles are hard movement walls for the actual route, but not for optimistic vision heuristics.
    pivot_wrp = PivotIterativeWRP(startTile, map, set(toDiscover), initialArmy=initialArmy, target_weights=target_weights, blocked_tile_indexes=blocked_tile_indexes)
    path = pivot_wrp.solve(cutoffTime=startTime + timeLimit)

    if path is None or path.length == 0:
        return None

    return path


#
# def bounded_suboptimal_search():
#     pass
#
#
# def suboptimal_search():
#     pass
#
#
# def anytime_search():
#     pass


# GPT LOL
# PRODUCED INITIALLY BY CHATGPT AND TWEAKED BY ME FROM
# https://ojs.aaai.org/index.php/ICAPS/article/view/6668/6522
#   https://www.youtube.com/watch?v=aMQdnotF9-g
# https://ojs.aaai.org/index.php/SOCS/article/download/18557/18346/22076

# grid = [
#     [0, 0, 1, 0],
#     [0, 1, 0, 0],
#     [0, 0, 0, 1],
#     [1, 0, 0, 0]
# ]


# THIS IS THE DUMB Seiraf A* IMPLEMENTATION, WHICH DOES NOT PREPROCESS THE GRAPH BUT SHOULD ALWAYS PRODUCE OPTIMAL RESULT; VERY VERY EXPENSIVE THOUGH (O(n^3) sort of range)
# https://ojs.aaai.org/index.php/ICAPS/article/view/6668/6522
class BasicAStarWRP:
    def __init__(self, start, map: MapBase, toDiscover: typing.Set[Tile]):
        self.start = start
        self.to_discover: typing.Set[Tile] = toDiscover
        self.map: MapBase = map
        self.open_list: typing.List[typing.Tuple[float, BasicAStarNode]] = []
        self.closed_set = set()
        self.start_node = BasicAStarNode(tile=start, unseen=self.to_discover)
        heapq.heappush(self.open_list, (self.start_node.total_estimated_cost, self.start_node))

    def heuristic(self, node: BasicAStarNode) -> float:
        # Singleton Heuristic; this is quite expensive, something like n^2
        h_singleton = 0
        for tile in node.unseen:
            h_singleton = max(h_singleton, min(self.map.get_distance_between(node.tile, t) for t in tile.adjacents if not t.isObstacle and not _is_uncertain_city_wall(self.map, t)))

        return h_singleton

    def solve(self) -> Path | None:
        current_f: float
        current_node: BasicAStarNode

        discoverLen = len(self.to_discover)
        bestPath = None
        iteration = 0
        while self.open_list:
            iteration += 1
            current_f, current_node = heapq.heappop(self.open_list)
            if iteration & 1023 == 0:
                logbook.info(f'iter {iteration}, open {len(self.open_list)}, closed {len(self.closed_set)}, current {current_node.tile} (unseen {len(current_node.unseen)}, cost so far {current_node.cost_so_far}, est total {current_node.total_estimated_cost})')
            if not current_node.unseen:
                bestPath = current_node.path
                break

            self.closed_set.add(current_node)

            for neighbor in current_node.tile.movable:
                # if neighbor in self.closed_list or neighbor.isObstacle:
                #     continue
                if neighbor.isObstacle or _is_uncertain_city_wall(self.map, neighbor):  # Don't let it path through uncertain predicted cities as those are unlikely to ACTUALLY be routable.
                    continue

                neighbor_node = BasicAStarNode(
                    neighbor,
                    # current_node.seen.union(a for a in neighbor.adjacents if a in current_node.unseen),
                    current_node.unseen.difference(neighbor.adjacents),
                    current_node.path + [neighbor],
                    current_node.cost_so_far + 1)  # actual cost is always 1.

                if neighbor_node in self.closed_set:
                    continue

                neighbor_node.heuristic_cost_remaining = self.heuristic(neighbor_node)
                neighbor_node.total_estimated_cost = neighbor_node.cost_so_far + neighbor_node.heuristic_cost_remaining

                # if neighbor_node not in self.open_list:  # The fuck, chatgpt? There is NO WAY we are supposed to do this. MAYBE we make a set of open entries to prevent adding duplicates, though.
                heapq.heappush(self.open_list, (neighbor_node.total_estimated_cost, neighbor_node))

        if not bestPath:
            return None

        finalPath = Path()
        for t in bestPath:
            finalPath.add_next(t)

        return finalPath


class BasicAStarNode:
    def __init__(
            self,
            tile: Tile,
            # seen: typing.Set[Tile],
            unseen: typing.Set[Tile],
            path: typing.List[Tile] | None = None,
            cost_so_far=0
    ):
        self.tile: Tile = tile
        # self.seen: typing.Set[Tile] = seen
        self.unseen: typing.Set[Tile] = unseen
        self.path = path or [tile]
        self.cost_so_far = cost_so_far
        self.heuristic_cost_remaining: float = 0
        self.total_estimated_cost: float = 0  # = self.cost_so_far + self.heuristic_cost_remaining
        self._hash: int = 0

    def __eq__(self, other: BasicAStarNode):
        return self.tile == other.tile and hash(self) == hash(other)  # and self.seen == other.seen

    def __hash__(self):
        # return hash((self.tile.tile_index, tuple(self.seen)))

        if self._hash == 0:
            self._hash = hash((self.tile.tile_index, tuple(self.unseen)))

        return self._hash

    def __lt__(self, other: BasicAStarNode):
        return (self.total_estimated_cost, 0-self.cost_so_far) < (other.total_estimated_cost, 0-other.cost_so_far)


class PivotComponent:
    def __init__(self, pivot: Tile, frontierNodes: typing.Set[Tile]):
        self.pivot: Tile = pivot
        self.frontier_nodes: typing.Set[Tile] = frontierNodes
        self._hash = 0

    def __eq__(self, other: PivotComponent):
        return self.pivot == other.pivot

    def __hash__(self):
        return hash(self.pivot.tile_index)

    def __lt__(self, other: PivotComponent):
        return len(self.frontier_nodes) < len(other.frontier_nodes)


class FrontierAStarNode:
    def __init__(
            self,
            tile: Tile,
            # seen: typing.Set[Tile],
            unseen: typing.Set[Tile],
            unseenComponents: typing.Set[PivotComponent],
            path: typing.List[Tile] | None = None,
            cost_so_far=0,
            army: int = 0,
            combat_cost: int = 0,
            lateness_cost: float = 0.0,
            remaining_weight: float = 0.0,
    ):
        self.tile: Tile = tile
        # self.seen: typing.Set[Tile] = seen
        self.unseen: typing.Set[Tile] = unseen
        self.unseen_components: typing.Set[PivotComponent] = unseenComponents
        self.path = path or [tile]
        self.cost_so_far = cost_so_far
        self.heuristic_cost_remaining: float = 0
        self.total_estimated_cost: float = 0  # = self.cost_so_far + self.heuristic_cost_remaining
        self.army = army
        self.combat_cost = combat_cost
        """Army spent capturing enemy/neutral tiles walked so far. Folded into
        total_estimated_cost so WRP dodges army when a cheaper detour exists."""
        self.lateness_cost = lateness_cost
        """Accumulated target-priority lateness: each step adds the priority weight of all
        still-unseen targets, so the total equals sum(weight * revealTurn) over targets -
        the weighted-completion-time objective that pulls high-value reveals early."""
        self.remaining_weight = remaining_weight
        """Priority weight of the node's still-unseen targets; bookkeeping for lateness_cost."""
        self._hash: int | None = None

    def __eq__(self, other: FrontierAStarNode) -> bool:
        return self.tile == other.tile and hash(self) == hash(other)  # and self.seen == other.seen

    def __hash__(self) -> int:
        # return hash((self.tile.tile_index, tuple(self.seen)))

        if self._hash is None:
            self._hash = hash((self.tile.tile_index, tuple(self.unseen)))

        return self._hash

    def __lt__(self, other: FrontierAStarNode) -> bool:
        return (self.total_estimated_cost, 0-self.cost_so_far) < (other.total_estimated_cost, 0-other.cost_so_far)


# # Example usage
# los_table = preprocess_los(grid)
# apsp = all_pairs_shortest_path(grid)
# start_tile = Tile(0, 0)
# astar_wrp = AStarWRP(start_tile, grid, los_table, apsp)
# path = astar_wrp.solve()
# print("Optimal Path:", path)

# THIS IS THE SMARTER Seiraf ABSTRACTED PIVOT TREE THING IMPLEMENTATION, WHICH DOES NOT PREPROCESS THE GRAPH BUT SHOULD ALWAYS PRODUCE OPTIMAL RESULT; VERY VERY EXPENSIVE THOUGH (O(n^3) sort of range)
class PivotWRP:
    """
    https://ojs.aaai.org/index.php/ICAPS/article/view/6668/6522
    """

    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
    # exponent applied to normalized target weights; >1 concentrates route priority on the
    # top-emergence candidates (0.93 -> 0.86 while 0.6 -> 0.36) so a route dives the
    # likely-general cluster before cleaning up the long tail of low-value tiles.
    TARGET_WEIGHT_SHARPENING = 2.0

    def __init__(self, start: Tile, map: MapBase, toDiscover: typing.Set[Tile], noLog: bool = True, initialArmy: int = 100000, target_weights: dict[int, float] | None = None):
        self.noLog: bool = noLog
        self.start: Tile = start
        self.to_discover: typing.Set[Tile] = toDiscover
        self.map: MapBase = map
        self.open_list: typing.List[typing.Tuple[float, FrontierAStarNode]] = []
        self.closed_set = set()
        self.initial_army: int = initialArmy
        # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
        # candidate tiles carry a priority weight (the armyTracker emergence value of the tile as a
        # general-location candidate). Normalizing to the largest weight keeps the lateness
        # coefficient meaningful across games/trackers whose raw emergence scale differs, and the
        # sharpening exponent concentrates priority on the few most-likely tiles - the route is a
        # dying sweep that usually never reaches the back half, so hitting the top cluster early
        # matters far more than covering a larger mass of mid-probability tiles slightly sooner.
        self.target_weights: dict[int, float] | None = None
        self.total_target_weight: float = 0.0
        if target_weights:
            max_weight = max(target_weights.values())
            if max_weight > 0:
                self.target_weights = {
                    tile_index: (weight / max_weight) ** PivotWRP.TARGET_WEIGHT_SHARPENING
                    for tile_index, weight in target_weights.items()
                    if weight > 0}
                self.total_target_weight = sum(self.target_weights.values())

        self.pivot_set: typing.Set[Tile] = self.build_pivots(toDiscover)

        self.component_lookup: MapMatrixInterface[PivotComponent | None] = None
        self.components: typing.Set[PivotComponent] = None
        self.frontiers: typing.Set[Tile] = None
        self.all_pairs_shortest_paths: typing.Dict[typing.Tuple[Tile, Tile], typing.List[Tile]] = None
        self.longest_crossing: int = 20
        """This is the max value our expensive heuristic value could ever return. So if we can shortcircuit the expensive heuristic stuff, then we should speed some stuff up."""
        # self.mst_set: typing.Set[Tile] = None
        # self.tsp_set: typing.Set[Tile] = None
        self.nxGraph: nx.Graph = None

        self.build_frontiers()

        # TODO once adding the TSP or MST heuristic with Jump Frontier Search
        # self.connect_graph()

        # nonComp = self.to_discover.difference(itertools.chain.from_iterable(c.frontier_nodes for c in self.components))
        # nonComp.difference_update(c.pivot for c in self.components)

        self.start_node: FrontierAStarNode = None

    def heuristic(self, node: FrontierAStarNode) -> float:
        # Singleton Heuristic; this is quite expensive, something like n^2
        # any move into the fog can reveal at most 3 new tiles (assuming we move 1 tile at a time).
        h_singleton = len(node.unseen) // 3
        # h_singleton = (len(node.unseen) + 2) // 3

        if h_singleton < self.longest_crossing:
            dmapper = self.map.distance_mapper
            # 19 seconds for 20 when always use components
            for component in node.unseen_components:
                # THIS HEURISTIC IS ALWAYS OPTIMAL WITH THE -1, DO NOT remove the -1, the heuristic MUST NEVER over-estimate
                # h_singleton = max(h_singleton, self.map.get_distance_between(component.pivot, node.tile) - 2)
                # THIS HEURISTIC IS ALWAYS OPTIMAL. FASTER!?
                h_singleton = max(h_singleton, min(dmapper.get_distance_between_dual_cache(t, node.tile) for t in component.frontier_nodes))
        else:
            # logbook.info(f'took advantage of longest crossing')
            pass

        # if node.army < 0:
        #     h_singleton += 100

        # # 16 s (-2)
        # for component in node.unseen_components:
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL WITH THE -2, DO NOT remove the -2, the heuristic MUST NEVER over-estimate
        #     h_singleton = max(h_singleton, self.map.get_distance_between(component.pivot, node.tile) - 2)
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL. FASTER!?
        #     # h_singleton = max(h_singleton, min(self.map.get_distance_between(t, node.tile) for t in component.frontier_nodes))

        # # 16 s (-1)
        # for component in node.unseen_components:
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL WITH THE -2, DO NOT remove the -2, the heuristic MUST NEVER over-estimate
        #     h_singleton = max(h_singleton, self.map.get_distance_between(component.pivot, node.tile) - 1)
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL. FASTER!?
        #     # h_singleton = max(h_singleton, min(self.map.get_distance_between(t, node.tile) for t in component.frontier_nodes))

        # # 16 s (-0)
        # for component in node.unseen_components:
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL WITH THE -2, DO NOT remove the -2, the heuristic MUST NEVER over-estimate
        #     h_singleton = max(h_singleton, self.map.get_distance_between(component.pivot, node.tile))
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL. FASTER!?
        #     # h_singleton = max(h_singleton, min(self.map.get_distance_between(t, node.tile) for t in component.frontier_nodes))

        # if len(node.unseen_components) > 3:
        #     for component in node.unseen_components:
        #         # THIS HEURISTIC DOESNT UNDERSTAND THAT YOU CAN SEE ACROSS DIAGONAL TO TILES AND THUS WILL PRODUCE BAD PLANS
        #         # h_singleton = max(h_singleton, self.map.get_distance_between(component.pivot, node.tile) - 2)
        #         # THIS HEURISTIC IS ALWAYS OPTIMAL. FASTER!?
        #         h_singleton = max(h_singleton, min(self.map.get_distance_between(t, node.tile) for t in component.frontier_nodes))
        # # elif len(node.unseen_components) > 3:
        # # # else:
        # #     for component in node.unseen_components:
        # #         # h_singleton = max(h_singleton, self.map.get_distance_between(component.pivot, node.tile))
        # #         h_singleton = max(h_singleton, min(self.map.get_distance_between(t, node.tile) for t in component.frontier_nodes))
        # else:
        #     # THIS HEURISTIC IS ALWAYS OPTIMAL. SLOW, THOUGH.
        #     for tile in node.unseen:
        #         h_singleton = max(h_singleton, min(self.map.get_distance_between(t, node.tile) for t in tile.adjacents if not t.isObstacle and not (t.isCity and t.isTempFogPrediction)))

        return h_singleton

    def solve(self, cutoffTime: float | None = None) -> Path | None:
        current_f: float
        current_node: FrontierAStarNode
        start = time.perf_counter()

        bestTurns = -1
        bestPath = None
        bestUnseen = 1000
        # bestUnseenReductionPerTurn = 0

        logbook.info(f'longest crossing {self.longest_crossing}')

        if not cutoffTime:
            cutoffTime = time.perf_counter() + 1000

        self.start_node = FrontierAStarNode(tile=self.start, unseen=self.to_discover, unseenComponents=self.components.copy(), army=self.initial_army)
        heapq.heappush(self.open_list, (self.start_node.total_estimated_cost, self.start_node))
        openList = self.open_list
        closedSet = self.closed_set
        frPlayers = self.map.get_teammates(self.start.player)
        iteration = 0
        while openList:
            iteration += 1
            current_f, current_node = heapq.heappop(openList)

            if current_node in closedSet:
                continue

            unseenCount = len(current_node.unseen)

            if unseenCount < bestUnseen:
                bestTurns = len(current_node.path) - 1
                bestPath = current_node.path
                bestUnseen = unseenCount

            if unseenCount == 0:
                break

            if iteration & 63 == 0:
                if cutoffTime < time.perf_counter():
                    logbook.info(f'watchman a* iter {iteration} terminating early after {time.perf_counter() - start:.4f}s with {bestUnseen} unseen still and length {len(bestPath)}.')
                    break

            if iteration & 1023 == 0:
                if iteration & 1023 == 0:
                    logbook.info(f'iter {iteration}, open {len(openList)}, closed {len(closedSet)}, current {current_node.tile} (unseenComp {len(current_node.unseen_components)}, unseen {len(current_node.unseen)}, cost so far {current_node.cost_so_far}, est total {current_node.total_estimated_cost})')
                    logbook.info(f'                   BEST unseen {bestUnseen} len {bestTurns}')

            # if len(current_node.unseen_components) == 0 and len(current_node.unseen) > 0:
            #     logbook.info(f'unseen components 0, but unseen: {current_node.unseen}')

            closedSet.add(current_node)

            for neighbor in current_node.tile.movable:
                if neighbor.isObstacle or _is_uncertain_city_wall(self.map, neighbor):  # Don't let it path through uncertain predicted cities as those are unlikely to ACTUALLY be routable.
                    continue

                component = self.component_lookup.raw[neighbor.tile_index]

                unseenComp = current_node.unseen_components
                if component:
                    unseenComp = unseenComp.difference((component,))

                # newPath = current_node.path.copy()
                # newPath.append(neighbor)
                newPath = current_node.path + [neighbor]
                repeat = len(current_node.path) > 1 and neighbor.tile is current_node.path[-2]
                newArmy = current_node.army
                if not repeat:
                    if neighbor.player in frPlayers:
                        newArmy += neighbor.army
                    else:
                        newArmy -= neighbor.army

                    newArmy -= 1

                if newArmy <= 2:
                    continue

                # diff = t for t in neighbor.adjacents if

                neighbor_node = FrontierAStarNode(
                    neighbor,
                    # current_node.seen.union(neighbor.adjacents),
                    current_node.unseen.difference(neighbor.adjacents),
                    unseenComp,
                    # current_node.unseen_components,
                    newPath,
                    current_node.cost_so_far + 1,  # actual cost is always 1.
                    army=newArmy
                )

                if neighbor_node in closedSet:
                    continue

                neighbor_node.heuristic_cost_remaining = self.heuristic(neighbor_node)
                neighbor_node.total_estimated_cost = neighbor_node.cost_so_far + neighbor_node.heuristic_cost_remaining - newArmy / 100

                # if neighbor_node not in openList:  # The fuck, chatgpt? There is NO WAY we are supposed to do this. MAYBE we make a set of open entries to prevent adding duplicates, though.
                heapq.heappush(openList, (neighbor_node.total_estimated_cost, neighbor_node))

        if not bestPath:
            logbook.info(f'PivotWRP complete after {time.perf_counter() - start:.5f}s with NO best path???')
            return None

        logbook.info(f'PivotWRP complete after {time.perf_counter() - start:.5f}s with {bestUnseen} unseen, len {len(bestPath) - 1}')

        finalPath = Path()
        for t in bestPath:
            finalPath.add_next(t)

        return finalPath

    def build_pivots(self, toDiscover: typing.Set[Tile]) -> typing.Set[Tile]:
        """Pivots are the least seen cells, with disjoint watchers"""
        pivots = set()
        validRemainingPivots = toDiscover.copy()
        leastSeen: typing.List[typing.Tuple[int, Tile]] = []
        """(numberOfUnseenAdjacents, tile)"""

        for t in toDiscover:
            numUnseenAdj = 0
            for adj in t.adjacents:
                if adj.isObstacle or _is_uncertain_city_wall(self.map, adj):
                    continue
                if adj not in toDiscover:
                    continue
                numUnseenAdj += 1

            heapq.heappush(leastSeen, (numUnseenAdj, t))

        while leastSeen:
            numUnseenAdj, tile = heapq.heappop(leastSeen)
            if tile not in validRemainingPivots:
                continue

            pivots.add(tile)
            validRemainingPivots.difference_update(itertools.chain.from_iterable(t.adjacents for t in tile.adjacents))
            validRemainingPivots.discard(tile)

        return pivots

    def build_frontiers(self):
        """
        Builds the frontier set, and the nxGraph, and adds the 0-weight frontier edges to the nx graph

        Frontier watchers are watchers of pivot p that have at least one neighboring
        cell that does not have LOS to p. For example, cell A is a
        frontier watcher but cell B is not. Frontier watchers are connected
        with frontier watchers of other pivots if the shortest
        path between them does not pass through other components
        in GDLS.

        Our pivot selection policy (Seiref et al. 2020) iteratively takes
        a cell P ∈ S.unseen with the fewest watchers and adds it to GDLS
        until no cell can be added to the set of LOS-disjoint pivots. This
        is a greedy policy that balances the pivots selection time and the
        quality of the heuristic derived from the GDLS that is formed.
        """

        start = time.perf_counter()

        # For us this is really simple since we already found our pivots.
        # frontiers = {t for t in itertools.chain.from_iterable(i.adjacents for i in self.pivot_set) if not (t.isCity and t.isTempFogPrediction)}

        frontiers = set()
        self.nxGraph = nx.Graph()

        component_lookup = MapMatrix(self.map)
        componentSet = set()

        for pivot in self.pivot_set:
            # component = set(t for t in pivot.adjacents if not (t.isObstacle or (t.isCity and t.isTempFogPrediction)))
            # component.add(pivot)
            componentWatchers = set()
            for t in pivot.adjacents:
                if t.isObstacle or _is_uncertain_city_wall(self.map, t):
                    continue

                canOnlyPathInThroughAnotherAdj = True
                for fromTile in t.movable:
                    if fromTile.isObstacle or _is_uncertain_city_wall(self.map, fromTile):
                        continue
                    if fromTile not in pivot.adjacents and fromTile is not pivot:
                        canOnlyPathInThroughAnotherAdj = False
                        break

                if canOnlyPathInThroughAnotherAdj:
                    # bypass this node as all its movable are part of this inbound pivot
                    continue

                self.nxGraph.add_edge(pivot.tile_index, t.tile_index, weight=0)
                componentWatchers.add(t)

            if len(componentWatchers) == 0:
                if DebugHelper.IS_DEBUGGING:
                    raise AssertionError(f'no watchers for {pivot.toString()}??? ({repr(pivot)}) - self.map.is_walled_city_game {self.map.is_walled_city_game}, self.map.is_low_cost_city_game {self.map.is_low_cost_city_game}')
                logbook.error(f'no watchers for {pivot}??? ({repr(pivot)}) - self.map.is_walled_city_game {self.map.is_walled_city_game}, self.map.is_low_cost_city_game {self.map.is_low_cost_city_game}. Ignoring tile...')
                continue

            frontiers.update(componentWatchers)
            component = PivotComponent(pivot, componentWatchers)
            for t in componentWatchers:
                component_lookup.raw[t.tile_index] = component

            component_lookup.raw[pivot.tile_index] = component
            componentSet.add(component)

        logbook.info(f' frontiers built in {time.perf_counter() - start:.4f}s')

        self.frontiers = frontiers
        self.components = componentSet
        self.component_lookup = component_lookup

    def connect_graph(self):
        start = time.perf_counter()
        self.frontiers.add(self.start)
        self.all_pairs_shortest_paths = {}
        ignorePairs = set()
        self.longest_crossing = 0

        logbook.info(f' graph before connecting: {self.nxGraph}')
        # ALL PAIRS SHORTEST PATHS, BUT ONLY FOR FRONTIERS
        for tile in self.frontiers:
            for otherTile in self.frontiers:
                if tile is otherTile:
                    continue

                pair = (tile, otherTile)
                if pair in ignorePairs:
                    continue

                existingPath = self.all_pairs_shortest_paths.get((otherTile, tile), None)
                if existingPath:
                    self.all_pairs_shortest_paths[pair] = existingPath
                    continue

                path = SearchUtils.a_star_find_raw_with_try_avoid([tile], otherTile, tryAvoid=self.frontiers, maxDepth=200, noLog=True)
                pathLen = len(path) - 1
                if pathLen > self.longest_crossing:
                    self.longest_crossing = pathLen

                if path:
                    skip = False
                    for pathTile in path[1:-1]:
                        # This respects the 'if the path between two frontiers must intersect another then the outer path should be removed
                        if pathTile in self.frontiers:
                            skip = True
                            if not self.noLog:
                                logbook.info(f'{tile}->{otherTile} MUST cross {pathTile}')
                            break

                            # self.paths.pop((pathTile, tile), None)
                            # self.paths.pop((tile, pathTile), None)
                            # self.paths.pop((pathTile, otherTile), None)
                            # self.paths.pop((otherTile, pathTile), None)
                            # ignorePairs.add((pathTile, tile))
                            # ignorePairs.add((tile, pathTile))
                            # ignorePairs.add((pathTile, otherTile))
                            # ignorePairs.add((otherTile, pathTile))

                    if skip:
                        ignorePairs.add((otherTile, tile))
                        continue

                    self.all_pairs_shortest_paths[pair] = path
                    self.nxGraph.add_edge(tile.tile_index, otherTile.tile_index, weight=len(path) - 1)

        self.frontiers.discard(self.start)

        logbook.info(f' graph connected (APSP frontiers) in {time.perf_counter() - start:.4f}s {self.nxGraph}')

        # start = time.perf_counter()
        # mst = nx.minimum_spanning_tree(self.nxGraph, algorithm='kruskal')
        # logbook.info(f' mst calced in {time.perf_counter() - start:.4f}s')
        # self.mst_set = {self.map.get_tile_by_tile_index(t) for t in mst}
        # logbook.info(f' mst retrieved in {time.perf_counter() - start:.4f}s')

    def get_tsp_path(self) -> Path | None:
        self.connect_graph()

        tileIndexList = TravelingSalesmanUtils.solve_tsp_path_nx_raw(self.map, self.nxGraph, self.pivot_set, self.start)
        if not tileIndexList:
            return None

        path = Path()
        prev = None
        for t in tileIndexList:
            tile = self.map.get_tile_by_tile_index(t)
            # if tile in self.pivot_set:
            #     continue
            # if tile is self.start:
            #     continue

            if prev:
                actualPath = self.all_pairs_shortest_paths.get((prev, tile), None)
                if not actualPath:
                    logbook.info(f'tsp MISSING ({prev} -> {tile})')
                    continue

                if actualPath[0] != prev:
                    actualPath = reversed(actualPath)

                for pathTile in actualPath:
                    logbook.info(f'tsp adding {pathTile} ({prev} -> {tile})')
                    path.add_next(pathTile)

            prev = tile

        logbook.info(f'TSP path {path}')
        return path


class PivotIterativeWRP(PivotWRP):
    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
    # scales the accumulated target lateness (normalized weights in [0,1] summed over unseen
    # targets per step) against turns+combat. At 1.0 a detour is worth taking when it reveals
    # ~1.0 total normalized weight one turn sooner - strong enough to dive through the
    # high-emergence cluster first instead of sweeping cheap low-value tiles along the way.
    TARGET_LATENESS_WEIGHT = 1.0

    def __init__(self, start: Tile, map: MapBase, toDiscover: typing.Set[Tile], initialArmy: int = 100000, noLog: bool = True, target_weights: dict[int, float] | None = None, blocked_tile_indexes: frozenset[int] = frozenset()):
        super().__init__(start, map, toDiscover, noLog, initialArmy, target_weights=target_weights)
        self.blocked_tile_indexes = blocked_tile_indexes

    def solve(self, cutoffTime: float | None = None) -> Path | None:
        current_f: float
        current_node: FrontierAStarNode

        bestPath = None
        bestUnseen = 1000
        bestTurns = 0
        bestUnseenPerTurn = 0
        bestSeenToLengthRatio = 0
        best_unseen_score = (float('inf'), float('inf'))
        # bestUnseenReductionPerTurn = 0

        logbook.info(f'longest crossing {self.longest_crossing}')

        if not cutoffTime:
            cutoffTime = time.perf_counter() + 1000

        cutoffThresh = 100
        w = 3.0
        start = time.perf_counter()
        lastStart = start
        fullCount = len(self.to_discover)

        quickIterCutoff = max(0.003, (cutoffTime - start) * 0.1)
        nextIterCutoffTime = min(cutoffTime, start + min(start + 1.0, quickIterCutoff))
        frPlayers = self.map.get_teammates(self.start.player)
        bestCost = 1000.0 * 1000

        while w >= 1.0 and cutoffTime >= time.perf_counter():
            start_node = FrontierAStarNode(tile=self.start, unseen=self.to_discover, unseenComponents=self.components.copy(), remaining_weight=self.total_target_weight)
            openList = []
            heapq.heappush(openList, (start_node.total_estimated_cost, start_node))
            closedSet = set()
            iteration = 0
            lenThreshs = [i + (cutoffThresh - i) * w for i in range(cutoffThresh + 2)]
            # logbook.info(f'lenThreshs {[e for e in enumerate(lenThreshs)]}')

            while openList:
                iteration += 1
                current_f, current_node = heapq.heappop(openList)

                unseenCount = len(current_node.unseen)

                if current_node in closedSet:
                    continue

                # curTurns = len(current_node.path) - 1
                # seenCount = fullCount - unseenCount
                # # seenPerTurn = seenCount / curTurns
                # costRat = seenCount / (curTurns + 5)
                # if curTurns > 0 and (costRat, curTurns) > (bestSeenToLengthRatio, bestTurns):
                #     bestTurns = curTurns
                #     bestPath = current_node.path
                #     bestUnseen = unseenCount
                #     bestSeenToLengthRatio = costRat

                # when targets carry priority weights, the best partial path is the one that
                # has the least priority weight left unseen (the high-emergence cluster must be
                # reached even when the route cannot cover everything), not just the fewest tiles.
                unseen_score = (
                    (current_node.remaining_weight, unseenCount)
                    if self.target_weights is not None
                    else (float(unseenCount), 0.0))
                if unseen_score < best_unseen_score:
                    bestTurns = len(current_node.path) - 1
                    bestPath = current_node.path
                    bestUnseen = unseenCount
                    best_unseen_score = unseen_score

                if unseenCount == 0:
                    curTurns = len(current_node.path) - 1
                    curCost = (
                        current_node.cost_so_far
                        + current_node.combat_cost
                        + current_node.lateness_cost * PivotIterativeWRP.TARGET_LATENESS_WEIGHT)
                    nextStart = time.perf_counter()
                    logbook.info(f'--W {w:.1f} iter {iteration} BEST unseen {bestUnseen} len {bestTurns} (vs {cutoffThresh})')
                    logbook.info(f'                  CUR unseen {unseenCount} len {curTurns} cost {curCost} (vs {cutoffThresh}) after {nextStart - start:.5f}s ({nextStart - lastStart:.5f}s)')
                    lastStart = nextStart
                    if bestPath is None or curCost < bestCost:
                        bestPath = current_node.path
                        bestCost = curCost
                        bestTurns = curTurns
                        bestUnseen = unseenCount
                    # Tests/test_AllIn.py::AllInTests.test_should_keep_diving_general_candidates_after_revealing_empty_tile:
                    # cutoffThresh stays a pure turn bound for the lenThreshs prune schedule;
                    # the accepted path is picked by turns + combat, which can legitimately
                    # exceed the turn bound when it buys a huge army dodge.
                    if curTurns < cutoffThresh:
                        cutoffThresh = curTurns
                    break

                if iteration & 63 == 0:
                    if nextIterCutoffTime < time.perf_counter():
                        logbook.info(f'watchman a* W {w:.1f} iter {iteration} terminating early after {time.perf_counter() - lastStart:.5f} with {bestUnseen} unseen still and length {len(bestPath) if bestPath else "None"}.')
                        nextIterCutoffTime = cutoffTime
                        break

                if iteration & 1023 == 0:
                    logbook.info(f'W {w:.1f} iter {iteration}, open {len(openList)}, closed {len(closedSet)}, current {current_node.tile} (unseenComp {len(current_node.unseen_components)}, unseen {len(current_node.unseen)}, cost so far {current_node.cost_so_far}, est total {current_node.total_estimated_cost})')
                    logbook.info(f'                   BEST unseen {bestUnseen} len {bestTurns} (vs {cutoffThresh})')

                # if len(current_node.unseen_components) == 0 and len(current_node.unseen) > 0:
                #     logbook.info(f'unseen components 0, but unseen: {current_node.unseen}')

                closedSet.add(current_node)

                for neighbor in current_node.tile.movable:
                    if (neighbor.isObstacle or _is_uncertain_city_wall(self.map, neighbor)
                            or neighbor.tile_index in self.blocked_tile_indexes):
                        continue

                    component = self.component_lookup.raw[neighbor.tile_index]

                    unseenComp = current_node.unseen_components
                    if component:
                        unseenComp = unseenComp.difference((component,))

                    # newPath = current_node.path.copy()
                    # newPath.append(neighbor)
                    newPath = current_node.path + [neighbor]

                    # diff = t for t in neighbor.adjacents if

                    # Tests/test_AllIn.py::AllInTests.test_should_keep_diving_general_candidates_after_revealing_empty_tile:
                    # charging through enemy armies costs the stack that has to execute the
                    # route; every non-team tile costs its army on entry, so fold that spend
                    # into f (not cost_so_far, which stays a pure turn count for lenThreshs).
                    # A 57-army wall then gets dodged by any detour under ~57 turns, while
                    # 1-2 army tiles are still taken when the detour costs more turns.
                    new_combat = current_node.combat_cost
                    if neighbor.player not in frPlayers:
                        new_combat += neighbor.army

                    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
                    # each step additionally charges the priority weight of everything still
                    # unseen after the move; summing that over the route equals
                    # sum(weight * revealTurn), so a route that reaches the likely-general
                    # cluster early beats a marginally cheaper route through dead tiles.
                    new_remaining_weight = current_node.remaining_weight
                    if self.target_weights is not None:
                        for adjacent in neighbor.adjacents:
                            if adjacent in current_node.unseen:
                                new_remaining_weight -= self.target_weights.get(
                                    adjacent.tile_index, 0.0)

                    neighbor_node = FrontierAStarNode(
                        neighbor,
                        # current_node.seen.union(neighbor.adjacents),
                        current_node.unseen.difference(neighbor.adjacents),
                        unseenComp,
                        # current_node.unseen_components,
                        newPath,
                        current_node.cost_so_far + 1,  # actual turn cost is always 1.
                        combat_cost=new_combat,
                        lateness_cost=current_node.lateness_cost + new_remaining_weight,
                        remaining_weight=new_remaining_weight)

                    if neighbor_node in closedSet:
                        continue

                    neighbor_node.heuristic_cost_remaining = self.heuristic(neighbor_node) * w

                    neighbor_node.total_estimated_cost = (
                        neighbor_node.cost_so_far
                        + neighbor_node.combat_cost
                        + neighbor_node.lateness_cost * PivotIterativeWRP.TARGET_LATENESS_WEIGHT
                        + neighbor_node.heuristic_cost_remaining)
                    if (neighbor_node.cost_so_far
                            + neighbor_node.heuristic_cost_remaining
                            >= lenThreshs[neighbor_node.cost_so_far]):
                        continue

                    # if neighbor_node not in openList:  # The fuck, chatgpt? There is NO WAY we are supposed to do this. MAYBE we make a set of open entries to prevent adding duplicates, though.
                    heapq.heappush(openList, (neighbor_node.total_estimated_cost, neighbor_node))

            w = w - 0.5
            # w = (w / 3) + 0.5
            self.open_list = openList
            self.closed_set = closedSet
            self.start_node = start_node
            nextIterCutoffTime = cutoffTime

        if not bestPath:
            logbook.info(f'PivotIterativeWRP complete after {time.perf_counter() - start:.5f}s with NO best path???')
            return None

        logbook.info(f'PivotIterativeWRP complete after {time.perf_counter() - start:.5f}s with {bestUnseen} unseen, len {len(bestPath) - 1}')

        finalPath = Path()
        for t in bestPath:
            finalPath.add_next(t)

        return finalPath


def mst_heuristic(remaining_tiles, start_tile, apsp):
    if not remaining_tiles:
        return 0

    vertices = [start_tile] + list(remaining_tiles)
    min_cost = float('inf')

    for edges in combinations(vertices, 2):
        u, v = edges
        cost = apsp[u][v]
        min_cost = min(min_cost, cost)

    return min_cost


def tsp_heuristic(remaining_tiles, start_tile, apsp):
    if not remaining_tiles:
        return 0

    vertices = [start_tile] + list(remaining_tiles)
    min_cost = float('inf')

    for perm in permutations(vertices):
        cost = 0
        for i in range(len(perm) - 1):
            cost += apsp[perm[i]][perm[i + 1]]
        min_cost = min(min_cost, cost)

    return min_cost
#
#
# # Example usage with heuristics
# remaining_tiles = set(Tile(x, y) for y in range(4) for x in range(4) if grid[y][x] == 0) - {start_tile}
# print("MST Heuristic:", mst_heuristic(remaining_tiles, start_tile, apsp))
# print("TSP Heuristic:", tsp_heuristic(remaining_tiles, start_tile, apsp))
def get_revealed_count_and_max_kill_turns_and_positive_path(
        map: MapBase,
        path: Path,
        toReveal: typing.Iterable[Tile],
        cutoffKillArmy: int = 0,
        maxKillTurnsDistanceOffsetCutoff: int = 15
) -> typing.Tuple[int, int, int, float, MapMatrixInterface[int], Path | None]:
    """
    @param map:
    @param path:
    @param toReveal:
    @param cutoffKillArmy: The 'extra' kill army required that will be used to cut the path short once not met.
    @param maxKillTurnsDistanceOffsetCutoff: Generally shouldnt need to change this. Any 'toReveal' tile that ends up further than this distance from any tile
    @return: (returnedPathRevealedCount, maxKillTurns, minKillTurns, avgKillTurns, killDistByUnrevealedTileMatrix, possiblyTrimmedPath)
    """
    if path is None:
        return 0, 1000, 1000, 1000.0, MapMatrix(map, 1000), path

    unrevealed = {t.tile_index for t in toReveal}
    ogLen = len(unrevealed)
    if ogLen == 0:
        return 0, 1000, 1000, 1000.0, MapMatrix(map, 1000), path

    distMap = MapMatrix(map, 1000)
    visited = set()
    wentPositive = False
    army = 0
    finalArmy = army
    i = 0
    t: Tile
    for i, t in enumerate(path.tileList):
        if t not in visited:
            if map.is_tile_friendly(t):
                army += t.army
            else:
                army -= t.army
            army -= 1

            if army <= cutoffKillArmy:
                if wentPositive:
                    break
            else:
                wentPositive = True

            finalArmy = army

            visited.add(t)
            for adj in t.adjacents:
                if adj.tile_index in unrevealed:
                    unrevealed.discard(adj.tile_index)
                    distMap.raw[adj.tile_index] = map.distance_mapper.get_distance_between(t, adj) + i

            if len(unrevealed) == 1:
                finalAdjIndex = unrevealed.pop()
                distMap.raw[finalAdjIndex] = map.distance_mapper.get_distance_between(t, map.tiles_by_index[finalAdjIndex]) + i

    if not wentPositive:
        logbook.warning(f'get_revealed_count_and_max_kill_turns_and_positive_path army NEVER went positive with starting cutoffArmy {cutoffKillArmy}. Path {path}')

    if i < path.length:
        path = path.get_subsegment(i)

    # distMap = SearchUtils.build_distance_map_matrix_with_start_dist(map, enumerate(path.tileList), maxDepth=15)

    maxKillTurns = max(distMap.raw[t.tile_index] for t in toReveal)
    minKillTurns = min(distMap.raw[t.tile_index] for t in toReveal)
    avgKillTurns = sum(distMap.raw[t.tile_index] for t in toReveal) / ogLen

    revealedCount = ogLen - len(unrevealed)

    path.value = finalArmy

    if revealedCount == 0 or not wentPositive:
        path = None

    return revealedCount, maxKillTurns, minKillTurns, avgKillTurns, distMap, path

