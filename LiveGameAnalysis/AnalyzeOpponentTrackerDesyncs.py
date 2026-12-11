"""Analyze opponent-tracker fog accounting against replay truth.

Replays a historical game forward from the exported replay moves and writes a
per-turn CSV comparing three independent views for each enemy player:

* truth: exact ownership/army distribution in the replay simulation;
* hist_*: the OpponentTracker values the live bot serialized into that turn's
  txtmap;
* resim_* (optional): the values produced by running the current
  OpponentTracker code through the same replay turn by turn.

The primary mismatch is the tracker pool total (fog gathered army + fog city
army) versus the exact amount of standing army the tracked player has in fog.
Raw city/general and excess-over-one variants are both emitted because the
tracker's historical semantics mix those baselines in different code paths.
"""

from __future__ import annotations

import argparse
import csv
import logbook
import sys
import typing
from dataclasses import asdict, dataclass
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from base.client.map import MapBase, PLAYER_CHAR_BY_INDEX, Tile
from Sim.GameSimulator import GameSimulatorHost
from LiveGameAnalysis.ScanReplaysForGeneralPrediction import (
    ReplayExport,
    export_replay,
    load_start_map,
    parse_footer,
)

LOG_CHANNEL = 'ot-desync'
LOGGER = logbook.Logger(LOG_CHANNEL)
DEFAULT_OUTPUT_ROOT = Path(r'C:\cascade-debug-output\generals-bot\opponent-tracker-desync')


@dataclass(slots=True)
class QueueTotals:
    """Aggregated contents of one serialized FogGatherQueue."""

    total_sum: int
    length: int
    gatherable_length: int
    max_size: int


@dataclass(slots=True)
class HistoricalTrackerState:
    """OpponentTracker state serialized into one live txtmap footer."""

    fog_available: int | None
    fog_available_true: int | None
    fog_city_army: int | None
    gathered_cycle: int | None
    fog_gather_moves: int | None
    visible_gather_moves: int | None
    fog_capture_moves: int | None
    visible_capture_moves: int | None
    queue_total: int | None
    queue_length: int | None
    queue_gatherable_length: int | None
    queue_max_size: int | None
    queue_raw: str


@dataclass(slots=True)
class TrackerTruthRow:
    """One mutable per-player/per-turn analysis row."""

    turn: int
    round_number: int
    replay_id: str
    perspective: int
    player: int
    username: str
    team: int

    true_score: int = 0
    true_tiles: int = 0
    true_standing: int = 0
    true_city_count: int = 0
    true_visible_tiles: int = 0
    true_visible_raw: int = 0
    true_visible_standing: int = 0
    true_visible_city_count: int = 0
    true_visible_city_raw: int = 0
    true_visible_city_standing: int = 0
    true_hidden_tiles: int = 0
    true_hidden_raw: int = 0
    true_hidden_standing: int = 0
    true_hidden_city_count: int = 0
    true_hidden_city_raw: int = 0
    true_hidden_city_standing: int = 0
    true_hidden_noncity_tiles: int = 0
    true_hidden_noncity_raw: int = 0
    true_hidden_noncity_standing: int = 0
    true_fog_cityraw_landexcess: int = 0
    true_hidden_max_tile_army: int = 0
    true_hidden_max_tile: str = ''
    true_general_army: int = 0
    true_general_tile: str = ''
    true_general_visible: int = 0

    move_category: str = 'none'
    move_text: str = ''
    move_half: int = 0
    move_army: int = 0
    move_source_visible: int = 0
    move_dest_visible: int = 0
    ff_move_army_all: int = 0
    ff_move_army_any_fog: int = 0
    ff_move_army_both_fog: int = 0
    ff_move_army_source_fog: int = 0
    ff_move_army_dest_fog: int = 0
    capture_move_army: int = 0
    capture_defense_army: int = 0
    capture_success: int | None = None
    capture_post_army: int | None = None

    true_score_delta: int | None = None
    true_tiles_delta: int | None = None
    true_standing_delta: int | None = None
    true_expected_income: int | None = None
    true_score_spent_or_lost: int | None = None
    true_standing_spent_or_lost: int | None = None

    cycle_ff_both_fog: int = 0
    cycle_ff_any_fog: int = 0
    cycle_ff_all: int = 0
    cycle_capture_sent: int = 0
    cycle_capture_defense: int = 0
    cycle_standing_spent_or_lost: int | None = None
    cycle_ff_both_fog_observed: int = 0
    cycle_ff_any_fog_observed: int = 0
    cycle_capture_sent_observed: int = 0
    cycle_capture_defense_observed: int = 0

    hist_fog_available: int | None = None
    hist_fog_available_true: int | None = None
    hist_fog_city_army: int | None = None
    hist_pool_total: int | None = None
    hist_gathered_cycle: int | None = None
    hist_fog_gather_moves: int | None = None
    hist_visible_gather_moves: int | None = None
    hist_fog_capture_moves: int | None = None
    hist_visible_capture_moves: int | None = None
    hist_queue_total: int | None = None
    hist_queue_length: int | None = None
    hist_queue_gatherable_length: int | None = None
    hist_queue_max_size: int | None = None
    hist_queue_excess: int | None = None
    hist_hidden_standing_estimate: int | None = None
    hist_queue_raw: str = ''

    resim_fog_available: int | None = None
    resim_fog_available_true: int | None = None
    resim_fog_city_army: int | None = None
    resim_pool_total: int | None = None
    resim_gathered_cycle: int | None = None
    resim_queue_total: int | None = None
    resim_queue_length: int | None = None
    resim_queue_max_size: int | None = None
    resim_queue_excess: int | None = None
    resim_hidden_standing_estimate: int | None = None

    finalized: bool = False


CSV_FIELDS: typing.Tuple[str, ...] = (
    'turn', 'round', 'replay_id', 'perspective', 'player', 'username', 'team',
    'true_score', 'true_tiles', 'true_standing', 'true_city_count',
    'true_visible_tiles', 'true_visible_raw', 'true_visible_standing',
    'true_visible_city_count', 'true_visible_city_raw', 'true_visible_city_standing',
    'true_hidden_tiles', 'true_hidden_raw', 'true_hidden_standing',
    'true_hidden_city_count', 'true_hidden_city_raw', 'true_hidden_city_standing',
    'true_hidden_noncity_tiles', 'true_hidden_noncity_raw', 'true_hidden_noncity_standing',
    'true_fog_cityraw_landexcess', 'true_hidden_max_tile_army', 'true_hidden_max_tile',
    'true_general_army', 'true_general_tile', 'true_general_visible',
    'move_category', 'move_text', 'move_half', 'move_army',
    'move_source_visible', 'move_dest_visible',
    'ff_move_army_all', 'ff_move_army_any_fog', 'ff_move_army_both_fog',
    'ff_move_army_source_fog', 'ff_move_army_dest_fog',
    'capture_move_army', 'capture_defense_army', 'capture_success', 'capture_post_army',
    'true_score_delta', 'true_tiles_delta', 'true_standing_delta',
    'true_expected_income', 'true_score_spent_or_lost', 'true_standing_spent_or_lost',
    'cycle_ff_both_fog', 'cycle_ff_any_fog', 'cycle_ff_all',
    'cycle_capture_sent', 'cycle_capture_defense', 'cycle_standing_spent_or_lost',
    'cycle_ff_both_fog_observed', 'cycle_ff_any_fog_observed',
    'cycle_capture_sent_observed', 'cycle_capture_defense_observed',
    'hist_fog_available', 'hist_fog_available_true', 'hist_fog_city_army', 'hist_pool_total',
    'hist_gathered_cycle', 'hist_fog_gather_moves', 'hist_visible_gather_moves',
    'hist_fog_capture_moves', 'hist_visible_capture_moves',
    'hist_queue_total', 'hist_queue_length', 'hist_queue_gatherable_length',
    'hist_queue_max_size', 'hist_queue_excess', 'hist_hidden_standing_estimate', 'hist_queue_raw',
    'hist_pool_minus_true_hidden_standing',
    'hist_pool_minus_true_cityraw_landexcess',
    'hist_hidden_standing_estimate_minus_true',
    'hist_city_minus_true_hidden_city_raw',
    'hist_city_minus_true_hidden_city_standing',
    'hist_queue_minus_true_hidden_noncity_raw',
    'hist_queue_length_minus_true_hidden_noncity_tiles',
    'hist_raw_validation_error',
    'hist_gathered_minus_true_ff_both_observed',
    'hist_gathered_minus_true_ff_any_observed',
    'hist_fog_available_negative',
    'resim_fog_available', 'resim_fog_available_true', 'resim_fog_city_army',
    'resim_pool_total', 'resim_gathered_cycle', 'resim_queue_total',
    'resim_queue_length', 'resim_queue_max_size', 'resim_queue_excess', 'resim_hidden_standing_estimate',
    'resim_pool_minus_true_hidden_standing',
    'resim_hidden_standing_estimate_minus_true',
    'resim_pool_minus_true_cityraw_landexcess',
    'resim_city_minus_true_hidden_city_raw',
    'resim_city_minus_true_hidden_city_standing',
    'resim_queue_minus_true_hidden_noncity_raw',
    'resim_queue_length_minus_true_hidden_noncity_tiles',
    'resim_raw_validation_error',
    'resim_gathered_minus_true_ff_both_observed',
    'resim_gathered_minus_true_ff_any_observed',
    'resim_fog_available_negative',
)

SUMMARY_FIELDS: typing.Tuple[str, ...] = (
    'replay_id', 'perspective', 'player', 'username', 'team', 'rows',
    'first_abs_hidden_est_mismatch_ge_3',
    'first_abs_hidden_est_mismatch_ge_5',
    'max_abs_hidden_est_mismatch', 'max_abs_hidden_est_turn',
    'min_hist_hidden_standing_estimate', 'min_hist_hidden_standing_estimate_turn',
    'first_negative_hist_hidden_standing_estimate',
    'first_abs_pool_standing_mismatch_ge_3',
    'first_abs_pool_standing_mismatch_ge_5',
    'first_abs_pool_cityraw_mismatch_ge_5',
    'max_abs_pool_standing_mismatch', 'max_abs_pool_standing_turn',
    'max_abs_pool_cityraw_mismatch', 'max_abs_pool_cityraw_turn',
    'min_hist_pool_total', 'min_hist_pool_turn',
    'first_negative_hist_fog_available',
    'max_abs_queue_mismatch', 'max_abs_queue_turn',
    'max_abs_city_raw_mismatch', 'max_abs_city_raw_turn',
)


def parse_gather_queue(raw: str) -> QueueTotals:
    """Parse the countxsize histogram emitted as ``ot_<player>_tcs``."""
    total_sum = 0
    length = 0
    gatherable_length = 0
    max_size = 0
    for token in raw.split('|'):
        if 'x' not in token:
            continue
        count_raw, size_raw = token.strip().strip('s').split('x', 1)
        count = int(count_raw)
        size = int(size_raw)
        total_sum += count * size
        length += count
        if size > 1:
            gatherable_length += count
        max_size = max(max_size, size if count > 0 else 0)
    return QueueTotals(total_sum, length, gatherable_length, max_size)


def optional_int(data: typing.Dict[str, str], key: str) -> int | None:
    """Read an integer footer key, returning None when absent or malformed."""
    value = data.get(key)
    if value is None:
        return None
    return int(value)


def load_historical_tracker_states(folder: Path) -> dict[int, dict[str, str]]:
    """Parse numeric txtmap footers keyed by turn."""
    states: dict[int, dict[str, str]] = {}
    for path in sorted((p for p in folder.glob('*.txtmap') if p.stem.isdigit()), key=lambda p: int(p.stem)):
        states[int(path.stem)] = parse_footer(path)
    if not states:
        raise ValueError(f'no numeric txtmap snapshots found in {folder}')
    return states


def historical_state_for(
        footer: typing.Dict[str, str],
        player: int,
        team: int) -> HistoricalTrackerState:
    """Extract one player's/team's serialized tracker values from a footer."""
    prefix = f'ot_{team}_stats_'
    player_char = PLAYER_CHAR_BY_INDEX[player]
    queue_raw = footer.get(f'ot_{player_char}_tcs', '')
    queue = parse_gather_queue(queue_raw) if queue_raw else None
    fog_available = optional_int(footer, f'{prefix}approximate_fog_army_available_total')
    fog_city = optional_int(footer, f'{prefix}approximate_fog_city_army')
    return HistoricalTrackerState(
        fog_available=fog_available,
        fog_available_true=optional_int(footer, f'{prefix}approximate_fog_army_available_total_true'),
        fog_city_army=fog_city,
        gathered_cycle=optional_int(footer, f'{prefix}approximate_army_gathered_this_cycle'),
        fog_gather_moves=optional_int(footer, f'{prefix}moves_spent_gathering_fog_tiles'),
        visible_gather_moves=optional_int(footer, f'{prefix}moves_spent_gathering_visible_tiles'),
        fog_capture_moves=optional_int(footer, f'{prefix}moves_spent_capturing_fog_tiles'),
        visible_capture_moves=optional_int(footer, f'{prefix}moves_spent_capturing_visible_tiles'),
        queue_total=queue.total_sum if queue is not None else None,
        queue_length=queue.length if queue is not None else None,
        queue_gatherable_length=queue.gatherable_length if queue is not None else None,
        queue_max_size=queue.max_size if queue is not None else None,
        queue_raw=queue_raw)


def apply_historical_state(row: TrackerTruthRow, state: HistoricalTrackerState) -> None:
    """Copy one historical state into the row."""
    row.hist_fog_available = state.fog_available
    row.hist_fog_available_true = state.fog_available_true
    row.hist_fog_city_army = state.fog_city_army
    if state.fog_available is not None and state.fog_city_army is not None:
        row.hist_pool_total = state.fog_available + state.fog_city_army
    row.hist_gathered_cycle = state.gathered_cycle
    row.hist_fog_gather_moves = state.fog_gather_moves
    row.hist_visible_gather_moves = state.visible_gather_moves
    row.hist_fog_capture_moves = state.fog_capture_moves
    row.hist_visible_capture_moves = state.visible_capture_moves
    row.hist_queue_total = state.queue_total
    row.hist_queue_length = state.queue_length
    row.hist_queue_gatherable_length = state.queue_gatherable_length
    row.hist_queue_max_size = state.queue_max_size
    if state.queue_total is not None and state.queue_length is not None:
        row.hist_queue_excess = state.queue_total - state.queue_length
        if row.hist_pool_total is not None:
            row.hist_hidden_standing_estimate = row.hist_queue_excess + row.hist_pool_total
    row.hist_queue_raw = state.queue_raw


def is_visible_to_perspective(perspective_map: MapBase, x: int, y: int) -> bool:
    """Return whether the tracking player's fog-of-war map currently sees a coordinate."""
    return perspective_map.GetTile(x, y).visible


def build_truth_row(
        sim_host: GameSimulatorHost,
        perspective: int,
        player: int,
        username: str,
        team: int,
        replay_id: str,
        hist_footers: dict[int, dict[str, str]],
        include_resim: bool) -> TrackerTruthRow:
    """Capture exact truth, the pending move, and tracker state for one turn."""
    sim_map = sim_host.sim.sim_map
    perspective_map = sim_host.get_player_map(perspective)
    turn = sim_map.turn
    row = TrackerTruthRow(
        turn=turn,
        round_number=turn // 50,
        replay_id=replay_id,
        perspective=perspective,
        player=player,
        username=username,
        team=team)

    score = sim_map.scores[player]
    row.true_score = score.total
    row.true_tiles = score.tiles
    row.true_standing = score.total - score.tiles

    hidden_max_tile: Tile | None = None
    for tile in sim_map.get_all_tiles():
        if tile.player != player:
            continue
        visible = is_visible_to_perspective(perspective_map, tile.x, tile.y)
        is_city_or_general = tile.isCity or tile.isGeneral
        if is_city_or_general:
            row.true_city_count += 1
        if visible:
            row.true_visible_tiles += 1
            row.true_visible_raw += tile.army
            row.true_visible_standing += tile.army - 1
            if is_city_or_general:
                row.true_visible_city_count += 1
                row.true_visible_city_raw += tile.army
                row.true_visible_city_standing += tile.army - 1
        else:
            row.true_hidden_tiles += 1
            row.true_hidden_raw += tile.army
            row.true_hidden_standing += tile.army - 1
            if is_city_or_general:
                row.true_hidden_city_count += 1
                row.true_hidden_city_raw += tile.army
                row.true_hidden_city_standing += tile.army - 1
            else:
                row.true_hidden_noncity_tiles += 1
                row.true_hidden_noncity_raw += tile.army
                row.true_hidden_noncity_standing += tile.army - 1
            if tile.army > row.true_hidden_max_tile_army:
                row.true_hidden_max_tile_army = tile.army
                hidden_max_tile = tile

    if hidden_max_tile is not None:
        row.true_hidden_max_tile = f'{hidden_max_tile.x},{hidden_max_tile.y}'
    row.true_fog_cityraw_landexcess = row.true_hidden_city_raw + row.true_hidden_noncity_standing

    general = sim_map.generals[player]
    if general is not None and general.player == player:
        row.true_general_army = general.army
        row.true_general_tile = f'{general.x},{general.y}'
        row.true_general_visible = 1 if is_visible_to_perspective(perspective_map, general.x, general.y) else 0

    move = sim_host.sim.moves[player]
    if move is not None:
        source = sim_map.GetTile(move.source.x, move.source.y)
        dest = sim_map.GetTile(move.dest.x, move.dest.y)
        row.move_text = f'{source.x},{source.y}->{dest.x},{dest.y}'
        row.move_half = 1 if move.move_half else 0
        row.move_source_visible = 1 if is_visible_to_perspective(perspective_map, source.x, source.y) else 0
        row.move_dest_visible = 1 if is_visible_to_perspective(perspective_map, dest.x, dest.y) else 0
        if source.player != player or source.army <= 1:
            row.move_category = 'illegal_or_empty'
        else:
            row.move_army = source.army // 2 if move.move_half else source.army - 1
            same_team = dest.player >= 0 and sim_map.team_ids_by_player_index[dest.player] == sim_map.team_ids_by_player_index[player]
            if same_team:
                row.move_category = 'friendly_gather'
                row.ff_move_army_all = row.move_army
                source_fog = row.move_source_visible == 0
                dest_fog = row.move_dest_visible == 0
                if source_fog or dest_fog:
                    row.ff_move_army_any_fog = row.move_army
                if source_fog and dest_fog:
                    row.ff_move_army_both_fog = row.move_army
                if source_fog:
                    row.ff_move_army_source_fog = row.move_army
                if dest_fog:
                    row.ff_move_army_dest_fog = row.move_army
            else:
                row.move_category = 'capture'
                row.capture_move_army = row.move_army
                row.capture_defense_army = dest.army

    footer = hist_footers.get(turn)
    if footer is not None:
        apply_historical_state(row, historical_state_for(footer, player, team))

    if include_resim:
        bot = sim_host.get_bot(perspective)
        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(player)
        if stats is not None:
            row.resim_fog_available = stats.approximate_fog_army_available_total
            row.resim_fog_available_true = stats.approximate_fog_army_available_total_true
            row.resim_fog_city_army = stats.approximate_fog_city_army
            row.resim_pool_total = stats.approximate_fog_army_available_total + stats.approximate_fog_city_army
            row.resim_gathered_cycle = stats.approximate_army_gathered_this_cycle
        queue = bot.opponent_tracker.get_player_gather_queue(player)
        row.resim_queue_total = queue.total_sum
        row.resim_queue_length = queue.length
        row.resim_queue_max_size = queue.cur_max_tile_size
        row.resim_queue_excess = queue.total_sum - queue.length
        if row.resim_pool_total is not None:
            row.resim_hidden_standing_estimate = row.resim_queue_excess + row.resim_pool_total

    return row


def finalize_previous_row(
        row: TrackerTruthRow,
        sim_host: GameSimulatorHost) -> None:
    """Fill one row's post-move outcome and exact scoreboard deltas."""
    if row.finalized:
        return
    sim_map = sim_host.sim.sim_map
    current_turn = sim_map.turn
    current_score = sim_map.scores[row.player]
    row.true_score_delta = current_score.total - row.true_score
    row.true_tiles_delta = current_score.tiles - row.true_tiles
    current_standing = current_score.total - current_score.tiles
    row.true_standing_delta = current_standing - row.true_standing
    row.true_expected_income = (
        row.true_city_count * (current_turn // 2 - row.turn // 2)
        + row.true_tiles * (current_turn // 50 - row.turn // 50))
    row.true_score_spent_or_lost = row.true_expected_income - row.true_score_delta
    row.true_standing_spent_or_lost = row.true_expected_income - row.true_standing_delta

    if row.move_category == 'capture' and row.move_text:
        dest_raw = row.move_text.split('->', 1)[1]
        x_raw, y_raw = dest_raw.split(',', 1)
        dest = sim_map.GetTile(int(x_raw), int(y_raw))
        row.capture_success = 1 if dest.player == row.player else 0
        row.capture_post_army = dest.army
    row.finalized = True


def add_cycle_accumulators(rows: list[TrackerTruthRow]) -> None:
    """Populate per-cycle cumulative replay-move accounting in-place."""
    cumulative: dict[tuple[int, int], dict[str, int]] = {}
    for row in sorted(rows, key=lambda r: (r.player, r.turn)):
        cycle = row.turn // 50
        key = (row.player, cycle)
        if key not in cumulative:
            cumulative[key] = {
                'ff_both': 0,
                'ff_any': 0,
                'ff_all': 0,
                'capture_sent': 0,
                'capture_defense': 0,
                'standing_spent': 0,
            }
        values = cumulative[key]
        row.cycle_ff_both_fog_observed = values['ff_both']
        row.cycle_ff_any_fog_observed = values['ff_any']
        row.cycle_capture_sent_observed = values['capture_sent']
        row.cycle_capture_defense_observed = values['capture_defense']
        values['ff_both'] += row.ff_move_army_both_fog
        values['ff_any'] += row.ff_move_army_any_fog
        values['ff_all'] += row.ff_move_army_all
        values['capture_sent'] += row.capture_move_army
        values['capture_defense'] += row.capture_defense_army
        if row.true_standing_spent_or_lost is not None:
            values['standing_spent'] += row.true_standing_spent_or_lost
        row.cycle_ff_both_fog = values['ff_both']
        row.cycle_ff_any_fog = values['ff_any']
        row.cycle_ff_all = values['ff_all']
        row.cycle_capture_sent = values['capture_sent']
        row.cycle_capture_defense = values['capture_defense']
        row.cycle_standing_spent_or_lost = values['standing_spent']


def optional_difference(left: int | None, right: int) -> int | None:
    """Subtract right from left while preserving missing tracker data."""
    if left is None:
        return None
    return left - right


def mismatch_value(row: TrackerTruthRow, prefix: str, name: str) -> int | None:
    """Read one derived mismatch field by prefix."""
    pool_total = row.hist_pool_total if prefix == 'hist' else row.resim_pool_total
    city = row.hist_fog_city_army if prefix == 'hist' else row.resim_fog_city_army
    queue = row.hist_queue_total if prefix == 'hist' else row.resim_queue_total
    queue_length = row.hist_queue_length if prefix == 'hist' else row.resim_queue_length
    fog = row.hist_fog_available if prefix == 'hist' else row.resim_fog_available
    hidden_estimate = row.hist_hidden_standing_estimate if prefix == 'hist' else row.resim_hidden_standing_estimate
    gathered = row.hist_gathered_cycle if prefix == 'hist' else row.resim_gathered_cycle
    if name == 'pool_hidden_standing':
        return optional_difference(pool_total, row.true_hidden_standing)
    if name == 'pool_cityraw':
        return optional_difference(pool_total, row.true_fog_cityraw_landexcess)
    if name == 'hidden_estimate':
        return optional_difference(hidden_estimate, row.true_hidden_standing)
    if name == 'gathered_ff_both_observed':
        return optional_difference(gathered, row.cycle_ff_both_fog_observed)
    if name == 'gathered_ff_any_observed':
        return optional_difference(gathered, row.cycle_ff_any_fog_observed)
    if name == 'city_raw':
        return optional_difference(city, row.true_hidden_city_raw)
    if name == 'city_standing':
        return optional_difference(city, row.true_hidden_city_standing)
    if name == 'queue_noncity':
        return optional_difference(queue, row.true_hidden_noncity_raw)
    if name == 'queue_length_count':
        return optional_difference(queue_length, row.true_hidden_noncity_tiles)
    if name == 'raw_validation':
        if queue is None or pool_total is None:
            return None
        return row.true_visible_raw + queue + pool_total - row.true_score
    if name == 'fog_negative':
        if fog is None:
            return None
        return 1 if fog < 0 else 0
    raise ValueError(f'unknown mismatch {prefix}/{name}')


def row_to_csv_dict(row: TrackerTruthRow) -> dict[str, object]:
    """Flatten one row, including derived mismatch columns."""
    values: dict[str, object] = asdict(row)
    values.pop('finalized')
    values.pop('round_number')
    values['round'] = row.round_number
    for prefix in ('hist', 'resim'):
        values[f'{prefix}_pool_minus_true_hidden_standing'] = mismatch_value(row, prefix, 'pool_hidden_standing')
        values[f'{prefix}_pool_minus_true_cityraw_landexcess'] = mismatch_value(row, prefix, 'pool_cityraw')
        values[f'{prefix}_hidden_standing_estimate_minus_true'] = mismatch_value(row, prefix, 'hidden_estimate')
        values[f'{prefix}_city_minus_true_hidden_city_raw'] = mismatch_value(row, prefix, 'city_raw')
        values[f'{prefix}_city_minus_true_hidden_city_standing'] = mismatch_value(row, prefix, 'city_standing')
        values[f'{prefix}_queue_minus_true_hidden_noncity_raw'] = mismatch_value(row, prefix, 'queue_noncity')
        values[f'{prefix}_queue_length_minus_true_hidden_noncity_tiles'] = mismatch_value(row, prefix, 'queue_length_count')
        values[f'{prefix}_raw_validation_error'] = mismatch_value(row, prefix, 'raw_validation')
        values[f'{prefix}_gathered_minus_true_ff_both_observed'] = mismatch_value(row, prefix, 'gathered_ff_both_observed')
        values[f'{prefix}_gathered_minus_true_ff_any_observed'] = mismatch_value(row, prefix, 'gathered_ff_any_observed')
        values[f'{prefix}_fog_available_negative'] = mismatch_value(row, prefix, 'fog_negative')
    return values


def summarize_rows(rows: list[TrackerTruthRow]) -> list[dict[str, object]]:
    """Build one compact desync summary row per tracked player."""
    summaries: list[dict[str, object]] = []
    players = sorted({row.player for row in rows})
    for player in players:
        player_rows = sorted((r for r in rows if r.player == player), key=lambda r: r.turn)
        if not player_rows:
            continue

        def valid_rows(selector: typing.Callable[[TrackerTruthRow], int | None]) -> list[tuple[int, int]]:
            result: list[tuple[int, int]] = []
            for item in player_rows:
                value = selector(item)
                if value is not None:
                    result.append((item.turn, value))
            return result

        pool_standing = valid_rows(lambda r: mismatch_value(r, 'hist', 'pool_hidden_standing'))
        pool_cityraw = valid_rows(lambda r: mismatch_value(r, 'hist', 'pool_cityraw'))
        hidden_estimate = valid_rows(lambda r: mismatch_value(r, 'hist', 'hidden_estimate'))
        queue_mismatch = valid_rows(lambda r: mismatch_value(r, 'hist', 'queue_noncity'))
        city_raw = valid_rows(lambda r: mismatch_value(r, 'hist', 'city_raw'))
        negative_fog = valid_rows(lambda r: mismatch_value(r, 'hist', 'fog_negative'))

        def first_at_least(values: list[tuple[int, int]], threshold: int) -> int | None:
            for turn, value in values:
                if abs(value) >= threshold:
                    return turn
            return None

        def max_abs(values: list[tuple[int, int]]) -> tuple[int | None, int | None]:
            if not values:
                return None, None
            turn, value = max(values, key=lambda pair: abs(pair[1]))
            return value, turn

        max_pool_standing, max_pool_standing_turn = max_abs(pool_standing)
        max_pool_cityraw, max_pool_cityraw_turn = max_abs(pool_cityraw)
        max_hidden_est, max_hidden_est_turn = max_abs(hidden_estimate)
        max_queue, max_queue_turn = max_abs(queue_mismatch)
        max_city, max_city_turn = max_abs(city_raw)
        first_negative = next((turn for turn, value in negative_fog if value == 1), None)
        first_negative_hidden_est = next(
            (r.turn for r in player_rows if r.hist_hidden_standing_estimate is not None and r.hist_hidden_standing_estimate < 0),
            None)
        min_pool_row = min(player_rows, key=lambda r: r.hist_pool_total if r.hist_pool_total is not None else 10 ** 9)
        min_hidden_est_row = min(
            player_rows,
            key=lambda r: r.hist_hidden_standing_estimate if r.hist_hidden_standing_estimate is not None else 10 ** 9)
        first = player_rows[0]
        summaries.append({
            'replay_id': first.replay_id,
            'perspective': first.perspective,
            'player': player,
            'username': first.username,
            'team': first.team,
            'rows': len(player_rows),
            'first_abs_hidden_est_mismatch_ge_3': first_at_least(hidden_estimate, 3),
            'first_abs_hidden_est_mismatch_ge_5': first_at_least(hidden_estimate, 5),
            'max_abs_hidden_est_mismatch': max_hidden_est,
            'max_abs_hidden_est_turn': max_hidden_est_turn,
            'min_hist_hidden_standing_estimate': min_hidden_est_row.hist_hidden_standing_estimate,
            'min_hist_hidden_standing_estimate_turn': min_hidden_est_row.turn,
            'first_negative_hist_hidden_standing_estimate': first_negative_hidden_est,
            'first_abs_pool_standing_mismatch_ge_3': first_at_least(pool_standing, 3),
            'first_abs_pool_standing_mismatch_ge_5': first_at_least(pool_standing, 5),
            'first_abs_pool_cityraw_mismatch_ge_5': first_at_least(pool_cityraw, 5),
            'max_abs_pool_standing_mismatch': max_pool_standing,
            'max_abs_pool_standing_turn': max_pool_standing_turn,
            'max_abs_pool_cityraw_mismatch': max_pool_cityraw,
            'max_abs_pool_cityraw_turn': max_pool_cityraw_turn,
            'min_hist_pool_total': min_pool_row.hist_pool_total,
            'min_hist_pool_turn': min_pool_row.turn,
            'first_negative_hist_fog_available': first_negative,
            'max_abs_queue_mismatch': max_queue,
            'max_abs_queue_turn': max_queue_turn,
            'max_abs_city_raw_mismatch': max_city,
            'max_abs_city_raw_turn': max_city_turn,
        })
    return summaries


def resolve_tracked_players(
        export: ReplayExport,
        game_map: MapBase,
        perspective: int,
        enemy: str) -> list[int]:
    """Resolve the tracked enemy set from all/index/username CLI input."""
    teams = MapBase.get_teams_array(game_map)
    own_team = teams[perspective]
    candidates = [
        player for player in sorted(export.generals)
        if player != perspective and teams[player] != own_team]
    if enemy.lower() in ('', 'all'):
        return candidates
    if enemy.isdigit():
        requested = int(enemy)
        if requested not in candidates:
            raise ValueError(f'enemy player {requested} is not a tracked non-teammate: {candidates}')
        return [requested]
    matches = [player for player in candidates if export.usernames[player] == enemy]
    if len(matches) != 1:
        raise ValueError(f'enemy username {enemy!r} matched {matches}; candidates={[(p, export.usernames[p]) for p in candidates]}')
    return matches


def analyze_game(
        folder: Path,
        out_dir: Path | None,
        include_resim: bool,
        enemy: str,
        server: str,
        max_turns: int | None) -> tuple[Path, Path]:
    """Run the replay comparison and write detail/summary CSVs."""
    replay_id = folder.name.rsplit('---', 1)[-1]
    if replay_id == folder.name:
        raise ValueError(f'game folder name does not end in ---<replayId>: {folder.name}')

    hist_footers = load_historical_tracker_states(folder)
    first_footer = hist_footers[min(hist_footers)]
    perspective = int(first_footer.get('player_index', '0'))

    output_dir = out_dir if out_dir is not None else DEFAULT_OUTPUT_ROOT / folder.name
    output_dir.mkdir(parents=True, exist_ok=True)
    export_dir = output_dir / 'exports' / replay_id
    export = export_replay(replay_id, export_dir, server, 0)
    if export is None:
        raise RuntimeError(f'could not export replay {replay_id}')

    game_map = load_start_map(export.start_map_path, perspective)
    if include_resim:
        sim_host = GameSimulatorHost(
            map=game_map,
            player_with_viewer=-1,
            allAfkExceptMapPlayer=True,
            botInitOnly=True)
        bot = sim_host.get_bot(perspective)
        bot.no_file_logging = True
        bot.run_background_work_synchronously = True
    else:
        sim_host = GameSimulatorHost(
            map=game_map,
            player_with_viewer=-1,
            afkPlayers=list(range(len(game_map.players))),
            botInitOnly=True)

    for player_index, moves_str in export.moves.items():
        sim_host.queue_player_moves_str(player_index, moves_str)

    tracked_players = resolve_tracked_players(export, game_map, perspective, enemy)
    teams = MapBase.get_teams_array(game_map)
    rows: list[TrackerTruthRow] = []
    latest_by_player: dict[int, TrackerTruthRow] = {}
    seen_turns: set[int] = set()

    def capture_turn() -> None:
        turn = game_map.turn
        if turn in seen_turns:
            return
        seen_turns.add(turn)
        for player in tracked_players:
            previous = latest_by_player.get(player)
            if previous is not None:
                finalize_previous_row(previous, sim_host)
            row = build_truth_row(
                sim_host=sim_host,
                perspective=perspective,
                player=player,
                username=export.usernames[player],
                team=teams[player],
                replay_id=replay_id,
                hist_footers=hist_footers,
                include_resim=include_resim)
            latest_by_player[player] = row
            rows.append(row)

    sim_host.run_between_turns(capture_turn)
    sim_turns = export.total_turns + 4
    if max_turns is not None:
        sim_turns = min(sim_turns, max_turns)
    sim_host.run_sim(run_real_time=False, turns=sim_turns)

    add_cycle_accumulators(rows)
    detail_path = output_dir / f'{folder.name}_opponent_tracker_desyncs.csv'
    summary_path = output_dir / f'{folder.name}_opponent_tracker_desync_summary.csv'
    with detail_path.open('w', encoding='utf-8', newline='') as detail_file:
        writer = csv.DictWriter(detail_file, fieldnames=list(CSV_FIELDS))
        writer.writeheader()
        for row in sorted(rows, key=lambda r: (r.player, r.turn)):
            writer.writerow(row_to_csv_dict(row))

    with summary_path.open('w', encoding='utf-8', newline='') as summary_file:
        writer = csv.DictWriter(summary_file, fieldnames=list(SUMMARY_FIELDS))
        writer.writeheader()
        for summary in summarize_rows(rows):
            writer.writerow(summary)

    LOGGER.info('wrote opponent tracker detail CSV to {}', detail_path)
    LOGGER.info('wrote opponent tracker summary CSV to {}', summary_path)
    return detail_path, summary_path


def main(argv: typing.Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    logbook.StreamHandler(
        sys.stdout,
        level=logbook.INFO,
        filter=lambda record, _handler: record.channel == LOG_CHANNEL,
        bubble=True).push_application()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_folder', help='grouped live-game log folder ending in ---<replayId>')
    parser.add_argument('--out-dir', help='output directory (default: cascade debug output)')
    parser.add_argument('--enemy', default='all', help='enemy player index or exact username; default all non-teammates')
    parser.add_argument('--server', default='auto', help='replay server source passed to ReplayTxtmapDump')
    parser.add_argument('--include-current-resim', action='store_true',
                        help='also run the current OpponentTracker implementation through the replay and emit resim_* columns')
    parser.add_argument('--max-turns', type=int, default=None, help='optional simulation turn cap for debugging')
    args = parser.parse_args(argv)

    folder = Path(args.game_folder)
    out_dir = Path(args.out_dir) if args.out_dir else None
    analyze_game(
        folder=folder,
        out_dir=out_dir,
        include_resim=args.include_current_resim,
        enemy=args.enemy,
        server=args.server,
        max_turns=args.max_turns)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
