from __future__ import annotations

import typing
from collections import deque
from dataclasses import dataclass, field

import logbook

from BotModules.BotStateQueries import BotStateQueries
from Interfaces import MapMatrixInterface
from MapMatrix import MapMatrix
from Models.Move import Move
from PerformanceTimer import PerformanceTimer
from base.client.map import MapBase, Tile

if typing.TYPE_CHECKING:
    from Algorithms.TileIslandBuilder import TileIsland, TileIslandBuilder
    from bot_ek0x45 import EklipZBot

"""
FlowAnalyzer - land-efficiency analysis for gathering.

Remind yourself of the economic axioms of the game in ECONOMY_README.md (repo
root) before changing this file. The short version: 4+ tiles are move-positive
to gather, 3s break even vs expansion, 2s should expand onto neutrals instead of
gathering, and 1s are a completely wasted move to traverse. A large tile is
ORPHANED when it has no ungathered efficient line back to an army sink - either
because we consumed its only route without spending it, or because we left it
for neutral expansion and then failed to expand it.

This module builds a crawlable flow graph that answers, per tile: "what MUST be
gathered in the same batch as this tile" (min* values) and "what COULD flow
through this tile" (max* values), so gather planners can combine chains of
tiles that must be gathered in the same batches instead of orphaning them.

Pipeline (recomputed every turn for now):
  1. BFS outward from the army sinks (target player's land / general / general
     + contested cities, depending on mode) filling flow_from / flow_to and
     depth_reached for every reachable pathable tile.
  2. First backpropagation (deepest entries first): populates the propagated
     min* conduit loads the border pass skip checks need.
  3. Border pass: add expansion flow_to options for our 2s/3s bordering
     neutrals and capture flow_to options for our tiles bordering target-enemy
     islands that are not contiguous with the main enemy island. Point values
     are kept in border_extra_capture_points so step 5 does not lose them.
  4. Reset propagated min/max back to per-tile init values (border points kept).
  5. Final backpropagation: min* = own contribution + every flow_from for
     which this tile is the only valid efficient flow target next round;
     max* = own contribution + every flow_from's max.

The TODO in _is_only_valid_efficient_flow_target's alternate-route check
(recursive conduit validation) is exercised by
Tests/test_FlowAnalyzer.py::FlowAnalyzerTests.test_should_force_gather_when_alternate_route_only_reaches_sink_through_small_tiles
"""


@dataclass(slots=True, eq=False)
class FlowAnalysisTileData:
    """
    Per-tile flow-analysis entry in FlowAnalyzer.tile_analysis_matrix.

    Gather values INCLUDE this tile's own contribution: gathering this tile
    costs one move (the move that walks its army out), yields tile.army - 1 of
    its own army (one must be left behind), and yields -tile.army - 1 for
    enemy/neutral tiles (they cost their defense plus the left-behind 1).
    """
    tile: Tile
    depth_reached: int
    """BFS depth from the sink. Starts at 0 for enemy land, so the first of our tiles out from enemy land is 1. -1 when unreached."""
    is_sink_seed: bool
    """True for BFS root tiles (target land / general / cities) - terminal flow_to destinations we just capture or contest."""
    flow_from: list[FlowAnalysisTileData]
    """All entries (one BFS level deeper) that could flow into this tile on the way to a sink."""
    flow_to: list[FlowAnalysisTileData]
    """All the places this tile is allowed to flow into, whether they meet the efficiency cutoff or not."""
    min_extra_gather_moves_needed: int
    """Moves you HAVE to spend gathering other tiles that MUST be gathered when you gather this tile, including this tile's own move."""
    min_extra_gather_army: int
    """Army arriving on this tile when you execute only the required (forced) upstream gathers. Negative for enemy/neutral traversal."""
    max_extra_gather_moves: int
    """Moves you COULD spend gathering every tile that COULD flow up this route. Always >= the min value."""
    max_extra_gather_army: int
    """Army arriving on this tile when you execute every possible upstream gather - the efficiency ceiling for exploring this tile."""
    min_extra_capture_points: int
    """Capture points inside the required gather cone (2 for target-team tiles, 1 for neutral or non-target enemy tiles)."""
    max_extra_capture_points: int
    """Capture points inside the full possible gather cone."""
    border_extra_capture_points: int
    """Capture-point value of expansion/capture routes added by the border pass, tracked separately so the between-pass reset does not lose it."""
    required_flow_from: list[FlowAnalysisTileData]
    """Subset of flow_from that MUST be gathered with this tile: entries whose only valid efficient flow target is this tile."""

    def __str__(self) -> str:
        return (f'FA({self.tile.x},{self.tile.y} d{self.depth_reached} '
                f'mv{self.min_extra_gather_moves_needed}-{self.max_extra_gather_moves} '
                f'a{self.min_extra_gather_army}-{self.max_extra_gather_army} '
                f'c{self.min_extra_capture_points}-{self.max_extra_capture_points} '
                f'req[{",".join(f"{f.tile.x},{f.tile.y}" for f in self.required_flow_from)}])')


@dataclass(slots=True)
class FlowAnalysisContext:
    """
    Inputs for one FlowAnalyzer.recalculate call. Assembled from bot state by
    FlowAnalyzer.recalculate_for_bot, or fabricated directly by unit tests.
    """
    target_player: int
    """Enemy player index whose land/general/cities are the army sinks. -1 disables the analysis."""
    target_player_expected_general_location: Tile | None
    """Known or predicted target general tile. Sole sink when all-in; anchor of the 'main' enemy island."""
    is_all_in: bool
    """True while any all-in state is active: sinks are just the target general."""
    contestable_enemy_cities: list[Tile]
    """Non-empty when winning on economy and trying to contest-and-hold enemy cities: sinks are general + cities."""
    overkill_leeway: int
    """Allowed slack when judging whether a source's forced gather overkills a non-contiguous enemy island."""


class FlowAnalyzer:
    """
    Computes per-tile flow data describing which friendly tiles must be
    gathered together in the same batch so large tiles are not orphaned behind
    consumed gather routes. Read ECONOMY_README.md for the economic model.
    """
    __slots__ = (
        'map',
        'tile_island_builder',
        'timer',
        'tile_analysis_matrix',
        'efficiency_cutoff',
        'gather_efficiency_samples_by_turn',
        'gather_efficiency_history_start_turn',
        'target_player',
        'target_team_id',
        '_visit_stack',
        '_main_target_island',
    )

    #: Floor for 'efficient conduit next round' when no gather history exists.
    #: Matches ECONOMY_README.md: gathering through tiles that will be < 3 next
    #: round is treated as inefficient (3s are the break-even boundary).
    DEFAULT_EFFICIENCY_CUTOFF: float = 3.0

    #: Rolling window, in turns, over which last-round gather efficiency is
    #: measured. One generals.io round is 50 turns.
    EFFICIENCY_WINDOW_TURNS: int = 50

    GATHER_EFFICIENCY_WINDOW_KEY: str = 'bot_flow_gather_efficiency_window'
    GATHER_EFFICIENCY_HISTORY_START_KEY: str = 'bot_flow_gather_efficiency_history_start'

    def __init__(
            self,
            map: MapBase,
            tile_island_builder: TileIslandBuilder,
            timer: PerformanceTimer,
    ):
        self.map: MapBase = map
        self.tile_island_builder: TileIslandBuilder = tile_island_builder
        self.timer: PerformanceTimer = timer
        self.tile_analysis_matrix: MapMatrixInterface[FlowAnalysisTileData | None] = MapMatrix(map, None)
        """One FlowAnalysisTileData per tile reached by the sink BFS; None (empty) for unreached tiles."""
        self.efficiency_cutoff: float = FlowAnalyzer.DEFAULT_EFFICIENCY_CUTOFF
        """Minimum next-round army a friendly conduit tile must reach to count as an efficient alternate gather route."""
        self.gather_efficiency_samples_by_turn: dict[int, tuple[int, int]] = {}
        """Per-turn (gather-size sum, gather-move count) samples inside the rolling efficiency window."""
        self.gather_efficiency_history_start_turn: int = 0
        """First turn for which continuous move history is known. Resume loads move this forward when prior history is absent."""
        self.target_player: int = -1
        self.target_team_id: int = -1
        self._visit_stack: list[FlowAnalysisTileData] = []
        """Entries in BFS visit order (shallowest first). Popped in reverse for deepest-first backpropagation."""
        self._main_target_island: TileIsland | None = None
        """The contiguous target-team island containing the expected general (or largest by army), for non-contiguous checks."""

    def recalculate_for_bot(self, bot: EklipZBot) -> None:
        """
        Per-turn entry point for live games: refreshes the rolling gather
        efficiency cutoff from our own recent moves, assembles the analysis
        context from bot state, and runs the full three-pass rebuild.
        """
        self.update_efficiency_cutoff(bot.history.move_history, self.map.turn)
        context = FlowAnalysisContext(
            target_player=bot.targetPlayer,
            target_player_expected_general_location=bot.targetPlayerExpectedGeneralLocation,
            is_all_in=BotStateQueries.is_all_in(bot),
            contestable_enemy_cities=list(bot.win_condition_analyzer.contestable_cities),
            overkill_leeway=FlowAnalyzer.get_overkill_leeway(self.map.turn))
        self.recalculate(context)

    def recalculate(self, context: FlowAnalysisContext) -> None:
        """
        Rebuilds the entire flow-analysis matrix: sink-seeded BFS, border
        expansion/capture pass, then deepest-first min/max backpropagation.
        """
        self.tile_analysis_matrix = MapMatrix(self.map, None)
        self._visit_stack = []
        self._main_target_island = None
        self.target_player = context.target_player
        self.target_team_id = -1
        if self.target_player < 0:
            return
        self.target_team_id = self.map.team_ids_by_player_index[self.target_player]
        seeds = self._get_sink_seeds(context)
        if len(seeds) == 0:
            return
        self._bfs(seeds)
        # First backpropagation populates the propagated min* values that the
        # border pass skip checks need (heavy-conduit and overkill checks are
        # meaningless on per-tile init values). The border pass then adds
        # expansion/capture flow_to options, values are reset, and a second
        # backpropagation rebuilds required/min/max with those options visible
        # (an entry with a valid expansion outlet is never a forced conduit).
        self._backpropagate()
        self._border_pass(context)
        self._reset_accumulated()
        self._backpropagate()
        if logbook.INFO:
            logbook.info(
                f'FLOW_ANALYZER t{self.map.turn} target={self.target_player} '
                f'sinks={len(seeds)} entries={len(self._visit_stack)} cutoff={self.efficiency_cutoff:.2f}')

    def dump_efficiency_window_state(self) -> list[str]:
        """Serialize the exact rolling efficiency evidence, not just the derived cutoff."""
        samples = ';'.join(
            f'{turn}:{size_sum}:{count}'
            for turn, (size_sum, count) in sorted(self.gather_efficiency_samples_by_turn.items()))
        return [
            f'{FlowAnalyzer.GATHER_EFFICIENCY_HISTORY_START_KEY}={self.gather_efficiency_history_start_turn}',
            f'{FlowAnalyzer.GATHER_EFFICIENCY_WINDOW_KEY}={samples}',
        ]

    def load_efficiency_window_state(self, data: dict[str, str], resume_turn: int) -> None:
        """
        Restore rolling efficiency evidence. Legacy txtmaps only carry the scalar cutoff;
        because their pre-resume move history is unknowable, exact sample collection starts at
        the resume turn and the scalar remains frozen until a full replacement window exists.
        """
        self.gather_efficiency_samples_by_turn = {}
        window_raw = data.get(FlowAnalyzer.GATHER_EFFICIENCY_WINDOW_KEY)
        if window_raw is None:
            self.gather_efficiency_history_start_turn = resume_turn
            return

        if window_raw:
            for sample_raw in window_raw.split(';'):
                parts = sample_raw.split(':')
                if len(parts) != 3:
                    raise AssertionError(f'invalid gather efficiency window sample {sample_raw}')
                turn, size_sum, count = (int(part) for part in parts)
                self.gather_efficiency_samples_by_turn[turn] = (size_sum, count)

        start_raw = data.get(FlowAnalyzer.GATHER_EFFICIENCY_HISTORY_START_KEY)
        # A missing start on an otherwise serialized window is treated conservatively as
        # post-resume-only evidence rather than incorrectly trusting it as continuous history.
        self.gather_efficiency_history_start_turn = (
            int(start_raw) if start_raw is not None else resume_turn)

    def _efficiency_history_covers_window(self, current_turn: int) -> bool:
        """
        True when the known sample history is authoritative for the rolling window. A normal
        game starts at turn 0/1, so its early partial window is complete evidence; a mid-game
        legacy resume only becomes authoritative after a full replacement window has elapsed.
        """
        if self.gather_efficiency_history_start_turn <= 1:
            return True
        return current_turn - self.gather_efficiency_history_start_turn >= FlowAnalyzer.EFFICIENCY_WINDOW_TURNS

    def update_efficiency_cutoff(self, move_history: dict[int, list[Move | None]], current_turn: int) -> None:
        """
        ECONOMY_README.md 'Efficiency cutoff': the average size of tile we
        collected last round is the floor for an efficient gather conduit this
        round. Measured over a rolling EFFICIENCY_WINDOW_TURNS window of our own
        gather moves (moves onto already-friendly tiles); kept when no data.
        """
        window_start = max(0, current_turn - FlowAnalyzer.EFFICIENCY_WINDOW_TURNS)
        for turn, moves in move_history.items():
            if turn < self.gather_efficiency_history_start_turn:
                continue
            if turn < window_start or turn >= current_turn:
                continue
            gather_size_sum = 0
            gather_count = 0
            for move in moves:
                if move is None or move.non_friendly:
                    continue
                # Move.army_moved is source.army - 1 at move time; the tile size collected was army_moved + 1.
                gather_size_sum += move.army_moved + 1
                gather_count += 1
            self.gather_efficiency_samples_by_turn[turn] = (gather_size_sum, gather_count)

        for turn in list(self.gather_efficiency_samples_by_turn.keys()):
            if turn < window_start or turn >= current_turn:
                del self.gather_efficiency_samples_by_turn[turn]

        if not self._efficiency_history_covers_window(current_turn):
            return

        gather_size_sum = 0
        gather_count = 0
        for size_sum, count in self.gather_efficiency_samples_by_turn.values():
            gather_size_sum += size_sum
            gather_count += count
        if gather_count > 0:
            self.efficiency_cutoff = max(2.0, gather_size_sum / gather_count)

    def get_tile_data(self, tile: Tile) -> FlowAnalysisTileData | None:
        """The flow entry for `tile`, or None when the tile was not reached from the sinks."""
        return self.tile_analysis_matrix[tile]

    def get_required_gather_chain(self, tile: Tile) -> list[FlowAnalysisTileData]:
        """
        Every entry that MUST be gathered in the same batch as `tile`, found by
        walking the required_flow_from edges built during backpropagation.
        Returned deepest-first-ish (DFS); empty when `tile` is unreached or has
        no forced upstream tiles.
        """
        entry = self.tile_analysis_matrix[tile]
        if entry is None:
            return []
        required: list[FlowAnalysisTileData] = []
        stack = [entry]
        while stack:
            cur = stack.pop()
            for fFrom in cur.required_flow_from:
                required.append(fFrom)
                stack.append(fFrom)
        return required

    @staticmethod
    def get_overkill_leeway(turn: int) -> int:
        """
        Leeway for the non-contiguous enemy island overkill check: early rounds
        are strict (0-1), later rounds tolerate 2-7 extra forced army before a
        capture is called overkill.
        """
        return min(7, max(0, turn // 100))

    def _get_sink_seeds(self, context: FlowAnalysisContext) -> list[Tile]:
        """
        BFS roots by mode (ECONOMY_README.md 'Sinks'):
          - all-in: just the target's (expected) general.
          - contesting cities: the general plus target-team and contestable cities.
          - normal: every visible target-team land tile.
        """
        general_loc = context.target_player_expected_general_location
        known_general = self.map.generals[context.target_player] if context.target_player >= 0 else None
        if known_general is not None and known_general.isGeneral:
            general_loc = known_general

        seeds: dict[int, Tile] = {}
        if context.is_all_in:
            if general_loc is not None:
                seeds[general_loc.tile_index] = general_loc
            return list(seeds.values())

        if len(context.contestable_enemy_cities) > 0:
            if general_loc is not None:
                seeds[general_loc.tile_index] = general_loc
            for tile in self.map.pathable_tiles:
                if tile.isCity and self.map.is_player_on_team_with(tile.player, self.target_player):
                    seeds[tile.tile_index] = tile
            for city in context.contestable_enemy_cities:
                if city.isPathable:
                    seeds[city.tile_index] = city
            return list(seeds.values())

        for tile in self.map.pathable_tiles:
            if self.map.is_player_on_team_with(tile.player, self.target_player):
                seeds[tile.tile_index] = tile
        return list(seeds.values())

    def _get_or_create_entry(self, tile: Tile) -> FlowAnalysisTileData:
        """
        Returns the existing matrix entry for `tile`, or creates it with the
        initialized gather values (own-move cost, own army yield or traversal
        cost, own capture points per ECONOMY_README.md scoring).
        """
        entry = self.tile_analysis_matrix[tile]
        if entry is not None:
            return entry

        gather_army, cap_points = self._init_gather_values(tile)
        entry = FlowAnalysisTileData(
            tile=tile,
            depth_reached=-1,
            is_sink_seed=False,
            flow_from=[],
            flow_to=[],
            min_extra_gather_moves_needed=1,
            min_extra_gather_army=gather_army,
            max_extra_gather_moves=1,
            max_extra_gather_army=gather_army,
            min_extra_capture_points=cap_points,
            max_extra_capture_points=cap_points,
            border_extra_capture_points=0,
            required_flow_from=[])
        self.tile_analysis_matrix[tile] = entry
        return entry

    def _init_gather_values(self, tile: Tile) -> typing.Tuple[int, int]:
        """
        Per-tile initialized (own) gather contribution and capture points:
        friendly tiles yield army - 1 (one must be left behind); enemy/neutral
        tiles cost army + 1 and give 1 point, 2 for target-team tiles.
        """
        if self.map.is_tile_friendly(tile):
            return tile.army - 1, 0
        cap_points = 1
        if self.map.is_player_on_team_with(tile.player, self.target_player):
            cap_points += 1
        return -tile.army - 1, cap_points

    def _bfs(self, seeds: list[Tile]) -> None:
        """
        Pass 1: BFS outward from the sinks. Enemy land seeds sit at depth 0
        with empty flow_to (terminal destinations); every deeper tile records
        flow_to toward shallower entries and is recorded in their flow_from.
        Backwards (already-visited, not-exactly-one-deeper) flow is excluded.
        """
        queue: deque[Tile] = deque()
        for seed in seeds:
            entry = self._get_or_create_entry(seed)
            if entry.depth_reached != -1:
                continue
            entry.depth_reached = 0
            entry.is_sink_seed = True
            self._visit_stack.append(entry)
            queue.append(seed)

        while queue:
            tile = queue.popleft()
            entry = self.tile_analysis_matrix[tile]
            depth = entry.depth_reached
            for neighbor in tile.movable:
                if not neighbor.isPathable:
                    continue
                nEntry = self.tile_analysis_matrix[neighbor]
                if nEntry is None:
                    nEntry = self._get_or_create_entry(neighbor)
                    nEntry.depth_reached = depth + 1
                    self._visit_stack.append(nEntry)
                    queue.append(neighbor)
                elif nEntry.depth_reached != depth + 1:
                    # Already visited at this level or shallower: backwards
                    # flow is never a valid gather direction.
                    continue
                nEntry.flow_to.append(entry)
                entry.flow_from.append(nEntry)

    def _get_full_island(self, tile: Tile) -> TileIsland | None:
        """The contiguous (full/parent) tile island containing `tile`, or None when it has no leaf island."""
        leaf = self.tile_island_builder.tile_island_lookup[tile]
        if leaf is None:
            return None
        if leaf.full_island is not None:
            return leaf.full_island
        return leaf

    def _get_main_target_island(self, context: FlowAnalysisContext) -> TileIsland | None:
        """
        The 'main island' the spec's non-contiguous checks measure against:
        the full island containing the target's expected general, falling back
        to the largest target-team full island by army when unknown.
        """
        general_loc = context.target_player_expected_general_location
        known_general = self.map.generals[self.target_player] if self.target_player >= 0 else None
        if known_general is not None and known_general.isGeneral:
            general_loc = known_general
        if general_loc is not None:
            island = self._get_full_island(general_loc)
            if island is not None:
                return island
        best: TileIsland | None = None
        for island in self.tile_island_builder.all_tile_islands:
            full = island.full_island if island.full_island is not None else island
            if full.team != self.target_team_id:
                continue
            if best is None or full.sum_army > best.sum_army:
                best = full
        return best

    def _border_pass(self, context: FlowAnalysisContext) -> None:
        """
        Pass 2: wire expansion/capture flow_to options that BFS cannot see:

          - our 2s and 3s bordering neutrals get the neutral as a flow_to
            (+1 point); a non-2 source whose first neutral leads to a second
            neutral additionally wires firstNeutral -> secondNeutral (+1 more),
            the two-deep expansion a 3 can fund.
          - any of our tiles bordering a target-enemy tile that is NOT
            contiguous with the main enemy island gets it as a +2 capture
            flow_to, unless its forced gather would overkill that island's
            contiguous army beyond `overkill_leeway`.

        Runs BETWEEN the two backpropagations: the first pass gives the skip
        checks real propagated conduit loads, and the second rebuild makes the
        added options visible to _is_only_valid_efficient_flow_target (an entry
        with a valid expansion outlet is never a forced conduit).
        """
        overkill_leeway = context.overkill_leeway
        self._main_target_island = self._get_main_target_island(context)
        for entry in self._visit_stack:
            tile = entry.tile
            if not self.map.is_tile_friendly(tile):
                continue
            for neighbor in tile.movable:
                if not neighbor.isPathable:
                    continue
                nEntry = self.tile_analysis_matrix[neighbor]
                if nEntry is None:
                    continue
                if neighbor.isNeutral:
                    if tile.army != 2 and tile.army != 3:
                        continue
                    if entry.min_extra_gather_moves_needed > 0 and entry.min_extra_gather_army / entry.min_extra_gather_moves_needed > 2:
                        # This source already must gather >=3-average army
                        # through it; spending it on neutral expansion would
                        # strand that load, so it gets no expansion option.
                        continue
                    if any(ft.tile is neighbor for ft in entry.flow_to):
                        continue
                    entry.flow_to.append(nEntry)
                    entry.border_extra_capture_points += 1
                    second_target = None
                    if tile.army != 2:
                        second_target = next((f for f in nEntry.flow_from if f.tile.isNeutral), None)
                    if second_target is not None:
                        # Tests/test_FlowAnalyzer.py: a 3 can fund a two-deep
                        # expansion (3 -> neutral -> neutral) = 2 points; wire
                        # the chain and take the second neutral out of the
                        # first neutral's flow_from so it is not double-seen.
                        entry.border_extra_capture_points += 1
                        nEntry.flow_to.append(second_target)
                        nEntry.flow_from.remove(second_target)
                elif (
                        self._main_target_island is not None
                        and self.map.is_player_on_team_with(neighbor.player, self.target_player)
                ):
                    island = self._get_full_island(neighbor)
                    if island is self._main_target_island:
                        continue
                    island_army = island.sum_army if island is not None else neighbor.army
                    if entry.min_extra_gather_moves_needed > 0 and (entry.min_extra_gather_army - overkill_leeway) > island_army:
                        # The forced gather behind this source would
                        # significantly overkill the disconnected island.
                        continue
                    if not any(ft.tile is neighbor for ft in entry.flow_to):
                        entry.flow_to.append(nEntry)
                    # +1 generic route capture point plus +1 bonus for ending
                    # on target-team land (2 total, vs 1 for neutral/non-target).
                    entry.border_extra_capture_points += 2

    def _reset_accumulated(self) -> None:
        """
        Resets every visited entry's backpropagated min/max and required set
        back to per-tile init values so _backpropagate can re-run after the
        border pass added flow_to options. flow_from/flow_to are untouched.
        """
        for entry in self._visit_stack:
            gather_army, cap_points = self._init_gather_values(entry.tile)
            entry.min_extra_gather_moves_needed = 1
            entry.min_extra_gather_army = gather_army
            entry.max_extra_gather_moves = 1
            entry.max_extra_gather_army = gather_army
            entry.min_extra_capture_points = cap_points + entry.border_extra_capture_points
            entry.max_extra_capture_points = cap_points + entry.border_extra_capture_points
            entry.required_flow_from.clear()

    def _backpropagate(self) -> None:
        """
        Pass 3: walk the BFS visit order deepest-first so every flow_from's
        min/max is final before the tiles above it accumulate it. Tiles with
        nothing positive to gather behind them (neutrals/enemies, friendly
        0s/1s) keep their initialized values - there is nothing to propagate.
        """
        for entry in reversed(self._visit_stack):
            has_positive_from = False
            for fFrom in entry.flow_from:
                if fFrom.max_extra_gather_army > 0:
                    has_positive_from = True
                    break
            if not has_positive_from and (not self.map.is_tile_friendly(entry.tile) or entry.tile.army <= 1):
                # Nothing behind this tile contributes army: leaf/dead-end.
                continue
            for fFrom in entry.flow_from:
                if self._is_only_valid_efficient_flow_target(entry, fFrom):
                    entry.required_flow_from.append(fFrom)
                    entry.min_extra_gather_army += fFrom.min_extra_gather_army
                    entry.min_extra_gather_moves_needed += fFrom.min_extra_gather_moves_needed
                    entry.min_extra_capture_points += fFrom.min_extra_capture_points
                entry.max_extra_gather_army += fFrom.max_extra_gather_army
                entry.max_extra_gather_moves += fFrom.max_extra_gather_moves
                entry.max_extra_capture_points += fFrom.max_extra_capture_points

    def _is_only_valid_efficient_flow_target(
            self,
            asking: FlowAnalysisTileData,
            source: FlowAnalysisTileData,
    ) -> bool:
        """
        True when `asking` is `source`'s ONLY flow_to that leads to an army
        sink efficiently next round - meaning `source` must be gathered
        whenever `asking` is gathered, or `source`'s army gets stranded.

        An alternative flow_to invalidates the requirement when:
          - it is non-friendly and `source` can capture it this turn
            (expansion / attack lines are valid alternative uses of the army), or
          - it is friendly, will reach >= efficiency_cutoff next round (+1
            growth), AND an efficient conduit path onward to a sink exists.
        """
        for fTo in source.flow_to:
            if fTo is asking:
                continue
            if not self.map.is_tile_friendly(fTo.tile):
                if self._could_capture_tile(source, fTo):
                    return False
            elif fTo.tile.army + 1 >= self.efficiency_cutoff:
                # TODO-covered: the alternate conduit must itself keep routing
                # efficiently - a big tile whose only onward flow_to is a wall
                # of 1s is NOT a valid next-round route, so the source is
                # still forced through `asking`. Recursive check per
                # Tests/test_FlowAnalyzer.py::FlowAnalyzerTests.test_should_force_gather_when_alternate_route_only_reaches_sink_through_small_tiles
                if self._alt_route_reaches_sink(fTo, {asking.tile.tile_index, source.tile.tile_index}):
                    return False
        return True

    def _alt_route_reaches_sink(self, entry: FlowAnalysisTileData, visiting: set[int]) -> bool:
        """
        DFS: does `entry` have ANY flow_to path to an army sink where every
        friendly conduit tile will be >= efficiency_cutoff next round? Sink
        seeds (adjacency to enemy land is itself an attack line) and
        capturable non-friendly tiles terminate the route successfully.
        Friendly flow_to edges always point strictly shallower, so `visiting`
        only guards the border-pass 2-chain edges.
        """
        for fTo in entry.flow_to:
            if fTo.is_sink_seed:
                return True
            if not self.map.is_tile_friendly(fTo.tile):
                if self._could_capture_tile(entry, fTo):
                    return True
                continue
            if fTo.tile.army + 1 < self.efficiency_cutoff:
                continue
            if fTo.tile.tile_index in visiting:
                continue
            visiting.add(fTo.tile.tile_index)
            if self._alt_route_reaches_sink(fTo, visiting):
                return True
        return False

    def _could_capture_tile(self, source: FlowAnalysisTileData, target: FlowAnalysisTileData) -> bool:
        """True when `source`'s movable army (army - 1) strictly beats `target`'s defense."""
        return source.tile.army - 1 > target.tile.army
