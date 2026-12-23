"""
LoopDetector: detects 'abusable loops' between two target tiles.

Motivation: when we capture a tile (e.g. a contested neutral city) that sits on the far side
of an obstacle wall from our defensive posture, the enemy holding that tile can run around the
wall in EITHER direction to threaten our general/cities. If we chase one way, they reverse and
take the other way - the wall between us creates a closed loop they can abuse indefinitely.
See UnitTests/test_LoopDetector.py for the canonical examples.

Model
-----
Two target tiles form a 'loop' when the meeting front of their two BFS waves is split into
multiple contiguous sections by an impassable 'breaker' (mountain / undiscovered obstacle /
costly neutral city wall). Each contiguous section is a 'loop path'. A pair whose meeting
front is a single contiguous section has NO loop (0 loops); two sections make 1 loop, three
make 2.

- Passability for this analysis = `not tile.isObstacle` (tile.movableNoObstacles): mountains,
  undiscovered obstacles and costly neutral cities all block (armies cannot path through a
  city they would have to capture). The two TARGET tiles are always enterable as endpoints.
- Crossing tile: a pathable tile the two BFS frontier waves arrive at within one layer of each
  other (|distA - distB| <= 1). Its 'crossing depth' is the layer the second wave arrives at:
  max(distA, distB). Tiles where one wave arrives much earlier are deep inside one side's
  territory and are NOT crossings - counting them would merge separate loop paths.
- Search bound: crossings are collected up to `first_meet_depth + max_extra_dist`, where
  first_meet_depth is the earliest layer at which the two waves meet anywhere. The extra depth
  finds the far 'arms' of each loop path around the ends of the breaker.
- Loop path (contiguous section): crossing tiles are unioned together when they are connected
  by a path of <= 2 moves through pathable tiles. The 2-move hop respects obstacles, so two
  crossing tiles on opposite sides of a 1-thick wall do NOT merge.
- Loop count = len(loop paths) - 1.
- Loop band / circumference: the 'rubber band' around the breaker between two loop paths - a
  closed walk that leaves a tile of one path, visits a tile of the other path, and comes back
  to the SAME start tile. On a 2d grid this is found WITHOUT min-cost-flow: seed a closed walk
  target1 -> pathA -> target2 -> pathB -> target1 out of four shortest-path legs, then relax it
  inward to a fixpoint (see _rubber_band_cycle). The band must end up enclosing at least one
  impassable tile - degenerate slivers through open corridor touching both paths but wrapping
  nothing are not real loops. A band enclosing two or more *isolated* singleton breakers is
  also rejected: a ring that wraps a scattered 1-thick tooth lattice is a fake mega-loop (each
  tooth only needs a small local detour - no committed wrong-side route exists). One singleton
  is fine (the classic single-mountain loop), as are thick multi-cell components (a real wall).
  The circumference is the number of moves to run the full band.
- Exploitability: a loop only helps the enemy if running around it beats doubling the direct
  route. For each loop path pair (shortestDepthPath, otherPath):
      exploitabilityTerm = (2 * minCrossingDepth_shortest) - minCrossingDepth_other
  and when positive it contributes term * circumference(shortest, other) 'loop vulnerability'
  points. The pair's exploitability score is the summed terms minus the TRUE distance between
  the two targets (never below 0). E.g.:
    - C/G around a single mountain: depths 2 and 2 -> (2*2 - 2) * 8 = 16 minus dist.
    - 11,10<->16,12: depths 5 and 6 -> (2*5 - 6) * 16 = 64 minus dist 12 = 52.
    - 11,10<->11,16: depths 3 and 7 -> (2*3 - 7) < 0 -> not exploitable: the direct route is
      under half the loop, so we could recapture and return in time to defend.
"""
from __future__ import annotations

import typing
from collections import deque
from dataclasses import dataclass

from Algorithms.FastDisjointSet import FastDisjointSet
from DistanceMapperImpl import UNREACHABLE
from Interfaces import MapMatrixInterface
from base.client.map import MapBase
from base.client.tile import Tile


@dataclass(slots=True)
class LoopBand:
    """A closed 'rubber band' (cycle) wrapping the impassable breaker between two loop paths."""
    tiles: typing.List[Tile]
    """The cycle's tiles in walk order - a simple closed walk, the start tile is NOT repeated."""

    circumference: int
    """Moves needed to circumnavigate the loop - equals len(tiles) for a simple tile cycle."""


@dataclass(slots=True)
class LoopBandAnalysis:
    """One contributing loop band plus the two crossing loop paths it bridges."""
    band: LoopBand
    path_a: typing.List[typing.Tuple[Tile, int]]
    """First contiguous crossing set (the shallower one) as (tile, crossingDepth) pairs."""
    path_b: typing.List[typing.Tuple[Tile, int]]
    """Second contiguous crossing set as (tile, crossingDepth) pairs."""
    anchor: Tile | None
    """The anchor tile this loop was measured against (the general/city in the pair)."""
    contribution: int
    """Weighted exploitability contribution of this band (term * circumference, weighted)."""


@dataclass(slots=True)
class LoopScoreResult:
    """Exploitability score plus every band that contributed - the band/path data is the
    render/debug payload (pink circles on band tiles, per-set target colors, CD## labels)."""
    score: int
    bands: typing.List[LoopBandAnalysis]


class LoopDetector:
    __slots__ = (
        'map',
    )

    def __init__(self, map: MapBase):
        self.map: MapBase = map

    def get_loop_path_crossings(
            self,
            tile_a: Tile,
            tile_b: Tile,
            max_extra_dist: int = 4
    ) -> typing.List[typing.List[typing.Tuple[Tile, int]]]:
        """
        Bidirectional-BFS meeting-front analysis between tile_a and tile_b.

        @param tile_a: first target tile (e.g. the candidate city)
        @param tile_b: second target tile (e.g. our general or a frontier city)
        @param max_extra_dist: how many layers past the first meeting layer to keep collecting
            crossings. Lets each loop path grow its far 'arms' around the ends of the breaker.
        @return: one inner list per contiguous loop path (disconnected crossing section).
            Each inner list holds (crossingTile, crossingDepth) tuples where crossingDepth is
            the BFS layer the second wave arrived at (max(distA, distB)). len(result) - 1 is
            the loop count: 1 list means no loop, 2 means a single abusable loop, etc.
        """
        if tile_a.tile_index == tile_b.tile_index:
            return []
        dists_a = self.map.distance_mapper.get_tile_dist_matrix(tile_a)
        dists_b = self.map.distance_mapper.get_tile_dist_matrix(tile_b)
        first_meet = self._first_meeting_depth(dists_a, dists_b)
        if first_meet is None:
            return []
        crossings = self._collect_crossing_tiles(dists_a, dists_b, first_meet, max_extra_dist)
        return self._cluster_crossings(crossings)

    def get_loop_band(
            self,
            tile_a: Tile,
            tile_b: Tile,
            loop_path_a: typing.List[typing.Tuple[Tile, int]],
            loop_path_b: typing.List[typing.Tuple[Tile, int]]
    ) -> LoopBand | None:
        """
        The tightest 'rubber band' touching both loop paths that wraps the impassable breaker
        between them - the closed walk an enemy can abuse between the two sides.

        A band starts at a tile of loop_path_a (or loop_path_b), visits a tile of the other
        path, and returns to the SAME start tile. On a 2d grid this is found by rubber-band
        relaxation rather than disjoint-paths search: seed the closed walk
        tile_a -> pathA -> tile_b -> pathB -> tile_a from four shortest-path legs off the
        cached distance matrices, then slide every cycle tile inward until nothing can move
        (see _rubber_band_cycle). The two analysis targets only SEED the band - they are not
        pinned, and relaxation may push them off the cycle entirely (e.g. the general does not
        end up on the t614 band). Band legs may route through the targets even though they are
        isObstacle (the loop the enemy runs goes through the contested tile itself).

        @param tile_a: first analysis target (seeds the band's outer arc)
        @param tile_b: second analysis target (seeds the band's outer arc)
        @param loop_path_a: one loop path from get_loop_path_crossings
        @param loop_path_b: another loop path from get_loop_path_crossings
        @return: the LoopBand including the ordered cycle tiles (for viewinfo highlighting),
            or None when the relaxed band encloses no impassable tile (no real loop).
        """
        if len(loop_path_a) == 0 or len(loop_path_b) == 0:
            return None
        tiles_a = {t for t, _depth in loop_path_a}
        tiles_b = {t for t, _depth in loop_path_b}
        return self._rubber_band_cycle(tiles_a, tiles_b, tile_a, tile_b)

    def get_loop_circumference(
            self,
            tile_a: Tile,
            tile_b: Tile,
            loop_path_a: typing.List[typing.Tuple[Tile, int]],
            loop_path_b: typing.List[typing.Tuple[Tile, int]]
    ) -> int:
        """
        Convenience wrapper: band circumference in moves, or 0 when no band exists.
        """
        band = self.get_loop_band(tile_a, tile_b, loop_path_a, loop_path_b)
        if band is None:
            return 0
        return band.circumference

    def get_max_loop_circumference(
            self,
            tile_a: Tile,
            tile_b: Tile,
            max_extra_dist: int = 4
    ) -> int:
        """
        Convenience wrapper: the circumnavigation between the two FURTHEST-APART loop paths
        (the pair maximizing manhattan distance between member tiles). On a 2d grid the
        intermediate loop paths are largely contained inside that pair's rectangle, so the
        furthest pair's band is the relevant loop size. 0 when there is no loop (a single
        contiguous meeting section or no meeting at all).

        @param tile_a: first target tile
        @param tile_b: second target tile
        @param max_extra_dist: extra crossing search depth, see get_loop_path_crossings
        @return: loop size in moves; 0 when tile_a and tile_b share no abusable loop.
        """
        paths = self.get_loop_path_crossings(tile_a, tile_b, max_extra_dist)
        if len(paths) < 2:
            return 0
        # rank path pairs by max manhattan gap between member tiles, furthest first;
        # on a 2d grid intermediate paths lie largely inside the furthest pair's
        # rectangle, so the furthest VALID band is the relevant loop size. When the
        # furthest pair's band is degenerate (e.g. it wrapped a permeable tooth
        # lattice and got rejected), fall back to the next-furthest pair.
        pairs: typing.List[typing.Tuple[int, int, int]] = []  # (gap, i, j)
        for i in range(len(paths)):
            for j in range(i + 1, len(paths)):
                gap = min(
                    self.map.manhattan_dist(t, u)
                    for t, _d in paths[i]
                    for u, _d2 in paths[j])
                pairs.append((gap, i, j))
        pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
        for _gap, i, j in pairs:
            band = self.get_loop_band(tile_a, tile_b, paths[i], paths[j])
            if band is not None:
                return band.circumference
        return 0

    def get_loop_exploitability_score(
            self,
            tile_a: Tile,
            tile_b: Tile,
            max_extra_dist: int = 4
    ) -> int:
        """
        How abusable the loops between tile_a and tile_b are, in 'loop vulnerability' points.

        A loop is only exploitable when running around it is faster than doubling the direct
        route: for the shortest crossing path (smallest min crossing_depth) and each other
        loop path, term = 2 * minDepth_shortest - minDepth_other. Positive terms contribute
        term * circumference(shortest, other). From the summed loop vulnerability we subtract
        the TRUE distance (not manhattan) between tile_a and tile_b. Negative totals clamp to
        0 (a non-exploitable pair contributes nothing).

        @return: the pair's exploitability number, >= 0.
        """
        return self._loop_exploitability_detail(tile_a, tile_b, max_extra_dist).score

    def _loop_exploitability_detail(
            self,
            tile_a: Tile,
            tile_b: Tile,
            max_extra_dist: int = 4
    ) -> LoopScoreResult:
        """
        get_loop_exploitability_score with the contributing bands attached: every positive
        term's (band, shortest path, other path) is returned for rendering/debugging.
        """
        paths = self.get_loop_path_crossings(tile_a, tile_b, max_extra_dist)
        if len(paths) < 2:
            return LoopScoreResult(score=0, bands=[])
        shortest = min(paths, key=lambda path: min(d for _t, d in path))
        shortest_min = min(d for _t, d in shortest)
        vulnerability = 0
        bands: typing.List[LoopBandAnalysis] = []
        for path in paths:
            if path is shortest:
                continue
            other_min = min(d for _t, d in path)
            term = 2 * shortest_min - other_min
            if term <= 0:
                continue
            band = self.get_loop_band(tile_a, tile_b, shortest, path)
            if band is None:
                continue
            vulnerability += term * band.circumference
            bands.append(LoopBandAnalysis(
                band=band,
                path_a=shortest,
                path_b=path,
                anchor=tile_b,
                contribution=term * band.circumference))
        dist = self.map.distance_mapper.get_distance_between(tile_a, tile_b)
        return LoopScoreResult(score=max(0, vulnerability - dist), bands=bands)

    def get_total_loop_exploitability(
            self,
            candidate: Tile,
            generals: typing.List[Tile],
            cities: typing.List[Tile],
            max_extra_dist: int = 4
    ) -> int:
        """
        Summed loop exploitability of a candidate tile against all relevant owned anchors.

        Targets = get_relevant_loop_check_targets(candidate, generals, cities): every general
        (our own plus teammates' generals in team games) plus the frontier cities. Each target
        pair contributes its clamped exploitability score; the general weighs 3x a city since
        losing the general is what actually matters.

        @param candidate: the tile being evaluated (e.g. a neutral city we may capture)
        @param generals: owned/team general tiles
        @param cities: owned city tiles
        @return: summed exploitability number, >= 0.
        """
        return self.get_total_loop_exploitability_detail(
            candidate, generals, cities, max_extra_dist).score

    def get_total_loop_exploitability_detail(
            self,
            candidate: Tile,
            generals: typing.List[Tile],
            cities: typing.List[Tile],
            max_extra_dist: int = 4
    ) -> LoopScoreResult:
        """
        get_total_loop_exploitability with the contributing bands attached across all
        anchors. Each returned LoopBandAnalysis carries its anchor and its WEIGHTED
        contribution (general anchors are 3x), for render/debug purposes.
        """
        targets = LoopDetector.get_relevant_loop_check_targets(candidate, generals, cities)
        general_set = set(generals)
        total = 0
        bands: typing.List[LoopBandAnalysis] = []
        for target in targets:
            weight = 3 if target in general_set else 1
            pair = self._loop_exploitability_detail(candidate, target, max_extra_dist)
            total += weight * pair.score
            for band_analysis in pair.bands:
                band_analysis.contribution *= weight
                bands.append(band_analysis)
        return LoopScoreResult(score=total, bands=bands)

    @staticmethod
    def compute_exploitability_factor(total_exploitability: int) -> float:
        """
        Convert a summed exploitability number into the distance multiplier used by
        CityAnalyzer viability: factor = (64 + exploitability) / 64. The factor multiplies the
        enemy side of the distance-between-generals scale - e.g. 16 -> 1.25x, 64 -> 2x.
        """
        return (64 + total_exploitability) / 64

    @staticmethod
    def get_relevant_loop_check_targets(
            candidate: Tile,
            generals: typing.List[Tile],
            cities: typing.List[Tile]
    ) -> typing.List[Tile]:
        """
        Reduce a candidate tile's loop-check targets to the minimal 'frontier' of owned tiles:

        - Generals are ALWAYS included (own + teammates') - even when another owned tile sits
          inside their rectangle, since the general is the exploitability target that matters.
        - A city is kept only when (a) the closed manhattan rectangle spanned by candidate and
          the city contains no other owned anchor (city or general), and (b) the city does
          NOT lie inside any general's rectangle - its loop is dominated by the general's.

        On the turn-614 1DYwJ6vgp map, candidate (11,10) against general (16,12) and cities
        {(16,13), (11,16), (17,16), (13,17)} reduces to {(16,12), (11,16)}: (16,13)'s rectangle
        contains (16,12), (17,16)'s contains both, (13,17)'s contains (11,16).

        TODO torus: the rectangle test uses raw coordinate boxes - on has_torus maps the two
        ways around the wrapped edge are not modelled yet (map.manhattan_dist IS torus-aware
        but this containment box is not).

        @param candidate: the tile being evaluated (e.g. a neutral city we may capture)
        @param generals: owned/team general tiles
        @param cities: owned city tiles
        @return: the reduced list of anchor tiles to loop-check, generals first
        """
        anchors = generals + cities
        kept = list(generals)
        for city in cities:
            # (a) the candidate<->city rectangle contains no other owned anchor
            cx0, cx1 = min(candidate.x, city.x), max(candidate.x, city.x)
            cy0, cy1 = min(candidate.y, city.y), max(candidate.y, city.y)
            contains_other = any(
                anchor is not city and cx0 <= anchor.x <= cx1 and cy0 <= anchor.y <= cy1
                for anchor in anchors)
            if contains_other:
                continue
            # (b) the city does not lie inside any general's candidate rectangle
            if any(
                min(candidate.x, gen.x) <= city.x <= max(candidate.x, gen.x)
                and min(candidate.y, gen.y) <= city.y <= max(candidate.y, gen.y)
                for gen in generals):
                continue
            kept.append(city)
        return kept

    def _first_meeting_depth(
            self,
            dists_a: MapMatrixInterface[int],
            dists_b: MapMatrixInterface[int]
    ) -> int | None:
        """
        Earliest BFS layer at which the two waves can meet: the minimum over pathable tiles of
        max(distA, distB) restricted to tiles with |distA - distB| <= 1 (both waves actually
        reach the tile within one layer of each other). None when the waves never meet.
        """
        raw_a = dists_a.raw
        raw_b = dists_b.raw
        best = None
        for tile in self.map.tiles_by_index:
            if tile.isObstacle:
                continue
            da = raw_a[tile.tile_index]
            db = raw_b[tile.tile_index]
            if da == UNREACHABLE or db == UNREACHABLE:
                continue
            if abs(da - db) > 1:
                continue
            depth = max(da, db)
            if best is None or depth < best:
                best = depth
        return best

    def _collect_crossing_tiles(
            self,
            dists_a: MapMatrixInterface[int],
            dists_b: MapMatrixInterface[int],
            first_meet_depth: int,
            max_extra_dist: int
    ) -> typing.List[typing.Tuple[Tile, int]]:
        """
        All crossing tiles: |distA - distB| <= 1 and max(distA, distB) <=
        first_meet_depth + max_extra_dist. Returns (tile, crossingDepth) tuples where
        crossingDepth = max(distA, distB).
        """
        cutoff = first_meet_depth + max_extra_dist
        raw_a = dists_a.raw
        raw_b = dists_b.raw
        crossings: typing.List[typing.Tuple[Tile, int]] = []
        for tile in self.map.tiles_by_index:
            if tile.isObstacle:
                continue
            da = raw_a[tile.tile_index]
            db = raw_b[tile.tile_index]
            if da == UNREACHABLE or db == UNREACHABLE:
                continue
            depth = max(da, db)
            if depth > cutoff:
                continue
            if abs(da - db) > 1:
                continue
            crossings.append((tile, depth))
        return crossings

    def _cluster_crossings(
            self,
            crossings: typing.List[typing.Tuple[Tile, int]]
    ) -> typing.List[typing.List[typing.Tuple[Tile, int]]]:
        """
        Group crossing tiles into contiguous loop paths via FastDisjointSet: union each
        crossing tile with every other crossing tile reachable within a <=2-move pathable
        (movableNoObstacles) BFS. The 2-move hop respects isObstacle so walls still split
        sections.
        """
        if len(crossings) == 0:
            return []
        crossing_tiles = {t for t, _depth in crossings}
        depth_of = {t: d for t, d in crossings}
        disjoint = FastDisjointSet(t for t, _depth in crossings)
        for tile, _depth in crossings:
            visited = {tile}
            frontier = [tile]
            for _hop in range(2):
                next_frontier: typing.List[Tile] = []
                for cur in frontier:
                    for neighbor in cur.movableNoObstacles:
                        if neighbor in visited:
                            continue
                        visited.add(neighbor)
                        next_frontier.append(neighbor)
                        if neighbor in crossing_tiles:
                            disjoint.merge(tile, neighbor)
                frontier = next_frontier
        paths: typing.List[typing.List[typing.Tuple[Tile, int]]] = []
        for subset in disjoint.subsets():
            group = [(t, depth_of[t]) for t in subset]
            group.sort(key=lambda entry: (entry[1], entry[0].tile_index))
            paths.append(group)
        paths.sort(key=lambda g: (g[0][1], g[0][0].tile_index))
        return paths

    def _rubber_band_cycle(
            self,
            tiles_a: typing.Set[Tile],
            tiles_b: typing.Set[Tile],
            tile_a: Tile,
            tile_b: Tile
    ) -> LoopBand | None:
        """
        Grid rubber-band contraction - the fast 2d substitute for an exact min-sum
        vertex-disjoint-paths search. Must complete in well under ~1ms on a local patch
        (whole detector budget: <=3ms per candidate pair).

        1. Seed: closed walk tile_a -> (first-hit tile of tiles_a) -> tile_b -> (first-hit
           tile of tiles_b) -> tile_a, built from four shortest-path legs off the cached
           distance matrices. The targets anchor the SEED only; they are not pinned.
        2. Relax to fixpoint: repeatedly scan the ring; any cycle tile (or edge segment) that
           can slide one step inward is moved, PROVIDED the walk stays closed, stays a simple
           cycle, does not increase in length, slides only through pathable
           (movableNoObstacles) plus target tiles, and keeps >= 1 tile of each set on the
           ring. Partial per-tile relaxation is allowed - a tile that can move inward MUST
           even when its edge-mates cannot (offset-wall maps where one end of an edge is
           blocked). Recheck every edge after each slide; repeat until no tile can move.
        3. The fixpoint ring is the band. If it encloses no impassable tile, the two 'sets'
           were not actually split by a breaker - return None.

        Cost: seed = 4 path reconstructions (~O(circumference)); relaxation = O(ring tiles x
        slides) and every slide moves a tile at least one step inward so it terminates in a
        few hundred constant-time checks on ~100-300 tile patches.
        """
        dists_a = self.map.distance_mapper.get_tile_dist_matrix(tile_a)
        dists_b = self.map.distance_mapper.get_tile_dist_matrix(tile_b)

        # deterministic pick among equal-distance set tiles: tile_index tie-break, since
        # set iteration order varies run to run and changes which fixpoint the band lands on
        start_a = min(tiles_a, key=lambda t: (dists_a.raw[t.tile_index], t.tile_index))
        start_b = min(tiles_b, key=lambda t: (dists_b.raw[t.tile_index], t.tile_index))
        # four legs: tile_a -> start_a -> tile_b -> start_b -> tile_a
        leg1 = list(reversed(self._walk_downhill(dists_a, start_a, tile_a)))
        leg2 = self._walk_downhill(dists_b, start_a, tile_b)
        leg3 = list(reversed(self._walk_downhill(dists_b, start_b, tile_b)))
        leg4 = self._walk_downhill(dists_a, start_b, tile_a)
        ring = self._canonicalize(leg1 + leg2[1:] + leg3[1:] + leg4[1:])
        if len(ring) < 3:
            return None

        bounds = self._patch_bounds(ring)
        interior = self._interior_passable(set(ring), bounds)
        while True:
            accepted = False
            for candidate in self._relaxation_candidates(
                    ring, interior, tiles_a, tiles_b, tile_a, tile_b):
                # progress measure: a move only counts as relaxation when it strictly
                # decreases (interiorCellCount, ringLength) lexicographically. Moves
                # that merely slide the band sideways through a cavity - e.g. a corner
                # tuck whose vacated tile remains interior - never decrease the measure
                # and are rejected, so the same move can never be taken twice in a row
                # and the loop cannot oscillate.
                candidate_interior = self._interior_passable(set(candidate), bounds)
                if len(candidate_interior) < len(interior) or (
                        len(candidate_interior) == len(interior)
                        and len(candidate) < len(ring)):
                    ring = candidate
                    interior = candidate_interior
                    accepted = True
                    break
            if not accepted:
                break

        enclosed = self._enclosed_impassables(set(ring), bounds)
        if len(enclosed) == 0:
            return None
        # 1-thick-breaker guard (test_comb_teeth_offset__not_massively_exploitable): a
        # band whose enclosure contains two or more *isolated* singleton breakers is a
        # fake mega-loop around a permeable tooth lattice - each tooth only needs a
        # small local detour so no committed wrong-side route exists. One singleton is
        # fine (the classic single-mountain loop); thick components of any count are
        # real barriers (the double-wall furthest band wraps two 2-thick walls).
        if self._count_singleton_impassable_components(enclosed) > 1:
            return None
        return LoopBand(tiles=ring, circumference=len(ring))

    def _walk_downhill(
            self,
            dists: MapMatrixInterface[int],
            start: Tile,
            dest: Tile
    ) -> typing.List[Tile]:
        """
        Reconstruct a shortest path start -> dest by stepping to a movable neighbor whose
        distance is exactly one less, per the distance matrix. dest may be an isObstacle
        analysis target - it is enterable as the path END only (the BFS records its distance
        but does not expand through it).
        """
        raw = dists.raw
        path = [start]
        cur = start
        while cur.tile_index != dest.tile_index:
            step_dist = raw[cur.tile_index] - 1
            # deterministic pick among equal-distance neighbors: tile_index tie-break, since
            # map tile.movable order is deliberately shuffled at load (MapBase.DO_NOT_RANDOMIZE)
            best: Tile | None = None
            for neighbor in cur.movable:
                if neighbor.isObstacle and neighbor.tile_index != dest.tile_index:
                    continue
                if raw[neighbor.tile_index] == step_dist and (
                        best is None or neighbor.tile_index < best.tile_index):
                    best = neighbor
            if best is None:
                # UnitTests/test_LoopDetector.py::test_passability_flip_outside_reachable_flood__invalidates_distance_matrices -
                # this fires when the distance matrix is stale relative to tile
                # passability (a flip that skipped distance_mapper.recalculate).
                # update_reachable fingerprints isObstacle exactly, so any flip
                # invalidates - a hit here means a mutation path bypasses both.
                raise AssertionError(
                    f'LoopDetector._walk_downhill: no downhill neighbor at {cur} '
                    f'(dist {raw[cur.tile_index]}) toward {dest}')
            path.append(best)
            cur = best
        return path

    def _patch_bounds(self, ring: typing.List[Tile]) -> typing.Tuple[int, int, int, int]:
        """
        (min_x, max_x, min_y, max_y) bounding box around the seed ring plus a 1-tile margin,
        clamped to the map. Torus maps use the whole map - wrapped boxes are not modelled.
        """
        if self.map.has_torus:
            return 0, self.map.cols - 1, 0, self.map.rows - 1
        min_x = min(t.x for t in ring) - 1
        max_x = max(t.x for t in ring) + 1
        min_y = min(t.y for t in ring) - 1
        max_y = max(t.y for t in ring) + 1
        return (
            max(0, min_x),
            min(self.map.cols - 1, max_x),
            max(0, min_y),
            min(self.map.rows - 1, max_y))

    def _interior_passable(
            self,
            ring_set: typing.Set[Tile],
            bounds: typing.Tuple[int, int, int, int]
    ) -> typing.Set[Tile]:
        """
        Pathable cells strictly inside the ring: flood every non-ring pathable border cell of
        the patch bbox through movableNoObstacles; unvisited pathable non-ring cells are
        interior. Impassable cells never flood (and can never be slid onto anyway).
        """
        min_x, max_x, min_y, max_y = bounds
        # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget_continuous:
        # relaxation evaluates this flood once per candidate. Tile.__hash__ is a Python method,
        # so use unique tile_index keys for the hot ring/exterior membership sets; the public
        # return type and exact tile membership are unchanged.
        ring_indices = {tile.tile_index for tile in ring_set}
        exterior_indices: set[int] = set()
        queue: typing.Deque[Tile] = deque()

        def _seed(tile: Tile | None):
            if tile is None or tile.isObstacle:
                return
            tile_index = tile.tile_index
            if tile_index in ring_indices or tile_index in exterior_indices:
                return
            exterior_indices.add(tile_index)
            queue.append(tile)

        for x in range(min_x, max_x + 1):
            _seed(self.map.GetTileModifierSafe(x, min_y))
            _seed(self.map.GetTileModifierSafe(x, max_y))
        for y in range(min_y + 1, max_y):
            _seed(self.map.GetTileModifierSafe(min_x, y))
            _seed(self.map.GetTileModifierSafe(max_x, y))

        while queue:
            cur = queue.popleft()
            for neighbor in cur.movableNoObstacles:
                neighbor_index = neighbor.tile_index
                if neighbor_index in exterior_indices or neighbor_index in ring_indices:
                    continue
                if not (min_x <= neighbor.x <= max_x and min_y <= neighbor.y <= max_y):
                    continue
                exterior_indices.add(neighbor_index)
                queue.append(neighbor)

        interior: typing.Set[Tile] = set()
        for x in range(min_x, max_x + 1):
            for y in range(min_y, max_y + 1):
                tile = self.map.GetTileModifierSafe(x, y)
                if tile is None or tile.isObstacle:
                    continue
                tile_index = tile.tile_index
                if tile_index in ring_indices or tile_index in exterior_indices:
                    continue
                interior.add(tile)
        return interior

    def _enclosed_impassables(
            self,
            ring_set: typing.Set[Tile],
            bounds: typing.Tuple[int, int, int, int]
    ) -> typing.Set[Tile]:
        """
        The impassable tiles the ring seals inside: flood the bbox border through ALL
        non-ring cells (impassable cells flood too - a mountain chain touching the ring's
        outside is not 'enclosed'); unreachable impassable cells are enclosed.
        """
        min_x, max_x, min_y, max_y = bounds
        # Same exact tile-index membership optimization as _interior_passable above.
        ring_indices = {tile.tile_index for tile in ring_set}
        exterior_indices: set[int] = set()
        queue: typing.Deque[Tile] = deque()

        def _seed(tile: Tile | None):
            if tile is None:
                return
            tile_index = tile.tile_index
            if tile_index in ring_indices or tile_index in exterior_indices:
                return
            exterior_indices.add(tile_index)
            queue.append(tile)

        for x in range(min_x, max_x + 1):
            _seed(self.map.GetTileModifierSafe(x, min_y))
            _seed(self.map.GetTileModifierSafe(x, max_y))
        for y in range(min_y + 1, max_y):
            _seed(self.map.GetTileModifierSafe(min_x, y))
            _seed(self.map.GetTileModifierSafe(max_x, y))

        while queue:
            cur = queue.popleft()
            # UnitTests/test_LoopDetector.py::test_enclosed_impassables__discovered_exterior_mountains_do_not_drop_band -
            # Tile.update strips newly discovered mountains from neighboring movable lists, while
            # undiscovered TILE_OBSTACLE predictions remain present. This flood must use the grid,
            # not movable, or exterior discovered mountains become unreachable and look enclosed.
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                neighbor = self.map.GetTileModifierSafe(cur.x + dx, cur.y + dy)
                if neighbor is None:
                    continue
                neighbor_index = neighbor.tile_index
                if neighbor_index in exterior_indices or neighbor_index in ring_indices:
                    continue
                if not (min_x <= neighbor.x <= max_x and min_y <= neighbor.y <= max_y):
                    continue
                exterior_indices.add(neighbor_index)
                queue.append(neighbor)

        enclosed: typing.Set[Tile] = set()
        for x in range(min_x, max_x + 1):
            for y in range(min_y, max_y + 1):
                tile = self.map.GetTileModifierSafe(x, y)
                if tile is None or not tile.isObstacle:
                    continue
                tile_index = tile.tile_index
                if tile_index in ring_indices:
                    continue
                if tile_index not in exterior_indices:
                    enclosed.add(tile)
        return enclosed

    @staticmethod
    def _count_singleton_impassable_components(enclosed: typing.Set[Tile]) -> int:
        """
        Number of enclosed impassable tiles that have NO 8-adjacent enclosed impassable
        neighbor (isolated singleton components). Two+ singletons means the band wrapped
        a scattered tooth lattice rather than a single committed barrier.
        """
        singletons = 0
        for tile in enclosed:
            if not any(neighbor in enclosed for neighbor in tile.adjacents):
                singletons += 1
        return singletons

    def _relaxation_candidates(
            self,
            ring: typing.List[Tile],
            interior: typing.Set[Tile],
            tiles_a: typing.Set[Tile],
            tiles_b: typing.Set[Tile],
            tile_a: Tile,
            tile_b: Tile
    ) -> typing.Generator[typing.List[Tile], None, None]:
        """
        Yields candidate relaxed rings in scan order, using only cheap local checks. The
        caller verifies each candidate actually shrinks (interiorCellCount, ringLength)
        before accepting it - lateral moves that keep the measure constant are never
        yielded-accepted, so no oscillation is possible.

        Moves tried per ring tile, in order:
        1. detour collapse - ring[i-1] and ring[i+1] are equal or adjacent: drop ring[i].
        2. corner tuck - ring[i] is a convex L-corner whose diagonal completion lies in the
           interior: slide it onto that cell.
        3. straight-run slide - a maximal same-x / same-y run shifts one step inward when
           every destination is interior (endpoints may merge into their ring neighbor
           'caps'). See _run_slide_candidates.
        All moves keep the ring a simple closed walk, never increase its length, and keep
        >= 1 tile of each loop path on the ring.
        """
        n = len(ring)
        ring_set = set(ring)
        for i in range(n):
            prev_t = ring[(i - 1) % n]
            cur = ring[i]
            next_t = ring[(i + 1) % n]
            # detour collapse / spur: prev and next coincide or are already adjacent
            if prev_t.tile_index == next_t.tile_index or (
                    abs(prev_t.x - next_t.x) + abs(prev_t.y - next_t.y) == 1):
                candidate = self._canonicalize(ring[:i] + ring[i + 1:])
                if len(candidate) >= 3 and self._ring_touches_sets(
                        set(candidate), tiles_a, tiles_b):
                    yield candidate
            # corner tuck: L-corner bulging outward, diagonal cell inside
            if not ((prev_t.x == next_t.x) or (prev_t.y == next_t.y)):
                cx = prev_t.x + next_t.x - cur.x
                cy = prev_t.y + next_t.y - cur.y
                corner = self.map.GetTileModifierSafe(cx, cy)
                if (corner is not None
                        and (not corner.isObstacle or corner is tile_a or corner is tile_b)
                        and corner in interior
                        and corner not in ring_set):
                    candidate = ring[:i] + [corner] + ring[i + 1:]
                    if self._ring_touches_sets(set(candidate), tiles_a, tiles_b):
                        yield candidate
        yield from self._run_slide_candidates(ring, interior, tiles_a, tiles_b, tile_a, tile_b)

    def _run_slide_candidates(
            self,
            ring: typing.List[Tile],
            interior: typing.Set[Tile],
            tiles_a: typing.Set[Tile],
            tiles_b: typing.Set[Tile],
            tile_a: Tile,
            tile_b: Tile
    ) -> typing.Generator[typing.List[Tile], None, None]:
        """
        Yields rings with one maximal straight run (all ring tiles sharing an x, or a y)
        slid one step inward. A slide is offered when every destination is
        interior-or-target, destinations do not touch the ring except by merging into the
        run's two neighbor 'cap' tiles, and the caps still connect (each run end's
        destination is adjacent to or equal to its cap).
        """
        n = len(ring)
        ring_set = set(ring)
        # maximal same-x and same-y contiguous runs; a run that would wrap the list seam
        # is split at index 0, which only makes enumeration more conservative, never invalid
        runs: typing.List[typing.Tuple[int, int, bool]] = []  # (start, end, is_vertical)
        for vertical in (True, False):
            i = 0
            while i < n:
                axis = ring[i].x if vertical else ring[i].y
                j = i
                while j + 1 < n and (ring[j + 1].x if vertical else ring[j + 1].y) == axis:
                    j += 1
                if j > i:  # runs are >= 2 tiles; single tiles are handled as corners
                    runs.append((i, j, vertical))
                i = j + 1

        for start, end, vertical in runs:
            for step in (1, -1):
                prev_cap = ring[(start - 1) % n]
                next_cap = ring[(end + 1) % n]
                dests: typing.List[Tile] = []
                valid = True
                for k in range(start, end + 1):
                    cur = ring[k]
                    if vertical:
                        dest = self.map.GetTileModifierSafe(cur.x + step, cur.y)
                    else:
                        dest = self.map.GetTileModifierSafe(cur.x, cur.y + step)
                    if dest is None:
                        valid = False
                        break
                    is_end = k == start or k == end
                    if dest in ring_set:
                        # only the run's ends may land on the ring, and only onto the caps
                        if not is_end or (dest is not prev_cap and dest is not next_cap):
                            valid = False
                            break
                    elif dest not in interior and dest is not tile_a and dest is not tile_b:
                        # destination outside the ring's interior (or impassable): not inward
                        valid = False
                        break
                    elif dest.isObstacle and dest is not tile_a and dest is not tile_b:
                        valid = False
                        break
                    dests.append(dest)
                if not valid:
                    continue
                # caps must still connect: first/last destination adjacent to or equal to
                # the run's outside neighbor tiles
                if not (abs(dests[0].x - prev_cap.x) + abs(dests[0].y - prev_cap.y) <= 1
                        and abs(dests[-1].x - next_cap.x) + abs(dests[-1].y - next_cap.y) <= 1):
                    continue
                candidate = self._canonicalize(ring[:start] + dests + ring[end + 1:])
                if len(candidate) < 3 or len(candidate) > len(ring):
                    continue
                if self._ring_touches_sets(set(candidate), tiles_a, tiles_b):
                    yield candidate

    @staticmethod
    def _ring_touches_sets(
            ring_set: typing.Set[Tile],
            tiles_a: typing.Set[Tile],
            tiles_b: typing.Set[Tile]
    ) -> bool:
        """The band must keep at least one tile of each loop path on the ring."""
        return any(t in ring_set for t in tiles_a) and any(t in ring_set for t in tiles_b)

    @staticmethod
    def _canonicalize(ring: typing.List[Tile]) -> typing.List[Tile]:
        """
        Drop consecutive duplicate tiles, including across the cyclic seam. Callers only
        pass closed walks, so adjacency is preserved by construction.
        """
        out: typing.List[Tile] = []
        for tile in ring:
            if len(out) > 0 and out[-1].tile_index == tile.tile_index:
                continue
            out.append(tile)
        while len(out) > 1 and out[0].tile_index == out[-1].tile_index:
            out.pop()
        return out
