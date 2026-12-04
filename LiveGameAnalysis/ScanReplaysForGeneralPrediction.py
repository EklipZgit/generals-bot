#!/usr/bin/env python3.14
"""Replay .gior games through the live simulator and grade general-prediction
metrics against exact in-sim ArmyTracker state — the large-corpus counterpart
to ScanRecentGamesForGeneralPrediction.py's txtmap reconstruction.

Per replay:
  1. ReplayTxtmapDump.js --turn 1 --moves-turns <n> exports the game-start
     true map plus every player's moves as queue_player_moves_str strings
     (cached under <out>/exports/<id>/).
  2. For EACH player perspective a GameSimulatorHost is built on the start
     map, all players' recorded moves are queued, and a real EklipZBot is
     attached via botInitOnly (receive_update_no_move -> init_turn: the full
     ArmyTracker pipeline runs, but no move picking is done — the replay's
     recorded moves drive the game).
  3. After each simulated turn, qualifying turns (second half, enough
     emergence sources and valid positions, enemy general still unknown)
     are evaluated by the SAME evaluate_bot_state the txtmap scanner uses.
     The true enemy general location is known from the start map — generals
     never move.

Rows are emitted in the exact MetricRow/GameResult shape the txtmap scanner
produces, so write_outputs gives identical CSV/XLSX/report artifacts under a
separate output dir.

Replay IDs come either from --replay-ids / --manifest, or fetched from the
game server: /api/replaysForUsername?u=<name>&count&offset filtered to
type==1v1 with turns >= --min-turns.

Sharding: --shard k/n partitions the replay list for parallel processes; each
shard writes its own CSVs under <out>/shard_<k>/. Merge afterwards with
--merge <out> to rebuild the combined report files.
"""

import argparse
import csv
import json
import os
import subprocess
import sys
import traceback
import typing
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

os.environ.setdefault('bypass_ui', 'True')

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import logbook

from base.client.map import MapBase, PLAYER_CHAR_BY_INDEX, Score, Tile
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from LiveGameAnalysis.ScanRecentGamesForGeneralPrediction import (
    Args,
    GameResult,
    MetricRow,
    CSV_FIELDS,
    evaluate_bot_state,
    fmt,
    mean_or_none,
    write_outputs,
)

LOG_CHANNEL = 'gp-replay-scan'
LOGGER = logbook.Logger(LOG_CHANNEL)

REPLAY_TOOLS_DIR = REPOSITORY_ROOT / 'ReplayTools'
DUMP_TOOL = REPLAY_TOOLS_DIR / 'ReplayTxtmapDump.js'
DEFAULT_OUTPUT_ROOT = Path(
    r'C:\cascade-debug-output\generals-bot\replay-prediction-scan')
REPLAYS_API = 'https://generals.io/api/replaysForUsername'
DUMP_TIMEOUT_S = 300

# Same qualifying gates as the txtmap scan.
MIN_EMERGENCES = 6
MIN_VALID_POSITIONS = 14
SECOND_HALF_AFTER = 0.5
DUMP_TURN = 1
MOVES_TURNS = 4000


@dataclass(slots=True)
class ReplayExport:
    """Parsed artifacts of one exported replay."""

    replay_id: str
    mode: str
    usernames: typing.List[str]
    generals: typing.Dict[int, typing.Tuple[int, int]]
    left_game_turns: typing.Dict[int, int]
    moves: typing.Dict[int, str]
    start_map_path: Path
    total_turns: int


@dataclass(slots=True)
class RunnerArgs:
    """Options for the replay runner (mirrors scanner Args fields it reuses)."""

    usernames: str
    count: int
    min_turns: int
    server: str
    out: str
    replay_ids: str
    manifest: str
    shard: str
    perspectives: str
    strict: bool
    merge_only: bool


# ---------------------------------------------------------------------------
# replay listing + export
# ---------------------------------------------------------------------------


def fetch_replay_ids(
        usernames: typing.List[str],
        count: int,
        min_turns: int,
        server: str,
        modes: typing.Set[str] | None = None) -> typing.List[str]:
    """Fetch replay IDs for the given usernames, newest first.

    ``modes`` filters the replay listing's ``type`` field; defaults to
    ``{'1v1'}``. Use ``{'classic'}`` for FFA-mode games.
    """
    if modes is None:
        modes = {'1v1'}
    ids: typing.List[str] = []
    per_user = max(1, count // len(usernames)) + 8
    for user in usernames:
        offset = 0
        collected = 0
        while collected < per_user and len(ids) < count * 2:
            url = (f'{REPLAYS_API}?u={urllib.parse.quote(user)}'
                   f'&count=200&offset={offset}')
            try:
                # generals.io 403s requests without a browser-ish UA.
                req = urllib.request.Request(
                    url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    page = json.loads(resp.read().decode('utf-8'))
            except Exception:
                logbook.warn(f'replay listing failed for {user}@{offset}: {traceback.format_exc(limit=1)}')
                break
            if not page:
                break
            for entry in page:
                if entry.get('type') not in modes:
                    continue
                if int(entry.get('turns') or 0) < min_turns:
                    continue
                rid = entry.get('id')
                if rid and rid not in ids:
                    ids.append(rid)
                    collected += 1
                    if collected >= per_user or len(ids) >= count:
                        break
            offset += 200
            if len(page) < 200:
                break
        if len(ids) >= count:
            break
    logbook.info(f'fetched {len(ids)} {sorted(modes)} replay ids for {usernames}')
    return ids[:count]


def parse_footer(path: Path) -> typing.Dict[str, str]:
    """Parse the key=value footer of a dumped txtmap."""
    footer: typing.Dict[str, str] = {}
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        if '=' in line:
            k, _, v = line.partition('=')
            footer[k.strip()] = v.strip()
    return footer


def export_replay(
        replay_id: str,
        export_dir: Path,
        server: str,
        total_turns_hint: int) -> ReplayExport | None:
    """Dump the turn-1 map + full-game move strings for one replay (cached)."""
    export_dir.mkdir(parents=True, exist_ok=True)
    map_path = export_dir / 'start.txtmap'
    moves_path = export_dir / 'moves.json'
    gior_path = export_dir / 'replay.gior'
    stdout_path = export_dir / 'dump_stdout.txt'

    if not moves_path.exists():
        args = [
            'node', str(DUMP_TOOL),
            '--replay-id', replay_id,
            '--server', server,
            '--turn', str(DUMP_TURN),
            '--out', str(map_path),
            '--moves-turns', str(MOVES_TURNS),
            '--save-replay', str(gior_path),
        ]
        try:
            proc = subprocess.run(
                args, cwd=str(REPLAY_TOOLS_DIR), capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=DUMP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            logbook.warn(f'{replay_id}: dump timed out')
            return None
        if proc.stdout is None:
            logbook.warn(f'{replay_id}: dump produced no stdout')
            return None
        stdout_path.write_text(proc.stdout, encoding='utf-8')
        (export_dir / 'dump_stderr.txt').write_text(proc.stderr, encoding='utf-8')
        if proc.returncode != 0 or not map_path.exists():
            logbook.warn(
                f'{replay_id}: dump failed rc={proc.returncode} '
                f'{proc.stderr.strip()[:300]}')
            return None

        moves: typing.Dict[int, str] = {}
        end_turn = 0
        for line in proc.stdout.splitlines():
            if line.startswith('ENDTURN|'):
                end_turn = int(line.split('|')[1])
                continue
            if not line.startswith('MOVES|'):
                continue
            parts = line.split('|')
            if len(parts) < 3:
                continue
            moves[int(parts[1])] = parts[2]
        moves_path.write_text(
            json.dumps({'moves': moves, 'end_turn': end_turn}),
            encoding='utf-8')

    moves_raw = json.loads(moves_path.read_text(encoding='utf-8'))
    if 'moves' in moves_raw:
        end_turn = int(moves_raw.get('end_turn', 0))
        moves_raw = moves_raw['moves']
    else:
        end_turn = 0
    moves = {int(k): v for k, v in moves_raw.items()}
    footer = parse_footer(map_path)
    # The replay-listing API calls FFA-mode games 'classic' while the dump
    # footer writes mode=ffa — normalize to the API vocabulary so --modes
    # filters both stages consistently.
    mode = {'ffa': 'classic'}.get(footer.get('mode', ''), footer.get('mode', ''))
    generals: typing.Dict[int, typing.Tuple[int, int]] = {}
    left_turns: typing.Dict[int, int] = {}
    usernames: typing.List[str] = []
    for char, idx in TextMapLoader.get_player_char_index_map():
        uname = footer.get(f'{char}Username')
        if uname is None:
            continue
        usernames.append(uname)
        gen = footer.get(f'{char}General')
        if gen:
            gx, gy = gen.split(',')
            generals[idx] = (int(gx), int(gy))
        lt = footer.get(f'{char}LeftGameTurn', '-1')
        left_turns[idx] = int(lt)

    # Total turns: the ENDTURN marker the dump emits after simming to game end
    # is exact (move strings undercount — chained a->b->c tokens expand to
    # several queued moves). Fall back to expanding tokens when absent.
    total = end_turn if end_turn > 0 else total_turns_hint
    if total <= 0:
        max_parts = max(
            (sum(max(1, tok.count('->')) for tok in m.split('  '))
             for m in moves.values()), default=0)
        total = DUMP_TURN + max_parts

    return ReplayExport(
        replay_id=replay_id,
        mode=mode,
        usernames=usernames,
        generals=generals,
        left_game_turns=left_turns,
        moves=moves,
        start_map_path=map_path,
        total_turns=total)


def load_start_map(path: Path, player_index: int) -> MapBase:
    """Build the sim ground-truth MapBase from the turn-1 dump."""
    raw = path.read_text(encoding='utf-8', errors='replace')
    board = TextMapLoader.load_map_from_string(raw)
    data = parse_footer(path)
    num_players = 0
    for char, index in TextMapLoader.get_player_char_index_map():
        if f'{char}Tiles' in data:
            num_players = index + 1
    teams = None
    if 'teams' in data:
        teams = [int(t) for t in data['teams'].split(',')]
        num_players = max(num_players, len(teams))
    usernames = [data.get(f'{PLAYER_CHAR_BY_INDEX[i]}Username', f'p{i}')
                 for i in range(num_players)]
    turn = int(data.get('turn', DUMP_TURN))
    game_map = MapBase(
        player_index=player_index,
        teams=teams,
        user_names=usernames,
        turn=turn,
        map_grid_y_x=board,
        replay_url='replay-prediction-scan')
    game_map.update_scores([Score(n, 1, 1, False) for n in range(num_players)])
    game_map.update_turn(turn)
    game_map.update(bypassDeltas=True)
    TextMapLoader.load_map_data_into_map(game_map, data)
    # The dump footer's player_index is always the dump's (0); the perspective
    # we actually sim must win, and friendly_team/team_ids must be re-derived
    # for it or allAfkExceptMapPlayer builds the bot host for the wrong seat.
    game_map.player_index = player_index
    game_map.friendly_team = MapBase.get_teams_array(game_map)[player_index]
    # This is a fresh game start, not a resume: the footer marks the map as a
    # txtmap resume, which makes ArmyTracker take the legacy-resume path and
    # disable spawn fairness for the whole replay.
    game_map.resume_data = {}
    game_map.resume_data_is_txtmap = False
    game_map.turn = turn
    return game_map


# ---------------------------------------------------------------------------
# per-perspective live sim + evaluation
# ---------------------------------------------------------------------------


# Base-field columns written by --tile-dump (the combinable raw signals).
TILE_DUMP_FIELDS = [
    'composite', 'ed', 'edUngated', 'emgLocality', 'edBonus',
    'pathConsistency', 'fair3', 'fairEd', 'connectedDist', 'connected',
]


def run_perspective(
        export: ReplayExport,
        perspective: int,
        strict: bool,
        tile_dump_file: typing.TextIO | None = None,
        min_emergences: int = MIN_EMERGENCES,
        min_valid: int = MIN_VALID_POSITIONS,
        max_turns: int | None = None) -> typing.List[GameResult]:
    """Sim the replay from one player's view and grade tracker state per turn.

    In 1v1 this grades the single enemy, exactly as before. In games with more
    than two players every non-teammate enemy is graded independently on each
    qualifying turn (each enemy's own emergence sources, valid positions, and
    known-general state gate its evaluation), returning one GameResult per
    enemy. Game names gain a ``v<enemy>`` suffix when more than one enemy is
    possible so (game, turn, metric) stays unique.
    """
    game_name = f'{export.replay_id}__p{perspective}'
    if perspective not in export.generals:
        return [GameResult(
            game_name, export.replay_id, perspective, -1, -1, -1, 0, [],
            0, 0, ['no perspective general in start dump'])]

    game_map = load_start_map(export.start_map_path, perspective)
    sim_host = GameSimulatorHost(
        map=game_map,
        player_with_viewer=perspective,
        allAfkExceptMapPlayer=True,
        botInitOnly=True)
    for p_idx, moves_str in export.moves.items():
        sim_host.queue_player_moves_str(p_idx, moves_str)

    bot = sim_host.get_bot(perspective)
    bot.no_file_logging = True
    bot.run_background_work_synchronously = True

    # Teammates are never graded — their tiles/alliance are known-friend.
    own_team = MapBase.get_teams_array(game_map)[perspective]
    enemies = [
        e for e in sorted(export.generals)
        if e != perspective
        and MapBase.get_teams_array(game_map)[e] != own_team]
    multi_enemy = len(export.generals) > 2

    total_turns = export.total_turns
    half_cut = total_turns * SECOND_HALF_AFTER
    rows_by_enemy: typing.Dict[int, typing.List[MetricRow]] = {
        e: [] for e in enemies}
    error_by_enemy: typing.Dict[int, int] = {e: 0 for e in enemies}
    known_by_enemy: typing.Dict[int, int] = {e: 0 for e in enemies}
    seen_turns: typing.Set[int] = set()
    tile_writer = csv.writer(tile_dump_file) if tile_dump_file else None

    def evaluate_this_turn():
        turn = game_map.turn
        if turn in seen_turns or turn <= half_cut:
            return
        seen_turns.add(turn)
        player_map = sim_host.get_player_map(perspective)
        tracker = bot.armyTracker
        dist_to_us = None
        for enemy in enemies:
            if player_map.generals[enemy] is not None:
                known_by_enemy[enemy] += 1
                continue
            enemy_sources = (
                set(tracker.uneliminated_emergence_events[enemy].keys())
                | tracker.unrecaptured_emergence_events[enemy])
            if len(enemy_sources) < min_emergences:
                continue
            valid = tracker.valid_general_positions_by_player[enemy]
            valid_loaded = sum(
                1 for t in player_map.get_all_tiles() if valid[t])
            if valid_loaded <= min_valid:
                continue
            expected_dist = None
            if multi_enemy:
                # Per-enemy analog of the 1v1 committed-path length: the mean
                # distance from our general to this enemy's emergence sources.
                # bot.shortest_path_to_target_player only exists for the
                # currently targeted enemy, so using it would normalize the
                # distance bonus by the wrong player's range.
                if dist_to_us is None:
                    dist_to_us = player_map.get_distance_matrix_including_obstacles(
                        bot.general)
                source_dists = [
                    dist_to_us.raw[s.tile_index] for s in enemy_sources]
                expected_dist = max(1, round(
                    sum(source_dists) / len(source_dists)))
            sink = None
            if tile_writer is not None:
                true_tx, true_ty = export.generals[enemy]

                def sink(
                        tile: Tile,
                        out: typing.Dict[str, float],
                        fields: typing.Dict[str, float]) -> None:
                    tile_writer.writerow(
                        [export.replay_id, perspective, enemy, turn,
                         tile.x, tile.y,
                         1 if (tile.x, tile.y) == (true_tx, true_ty) else 0]
                        + [fields.get(f, '') for f in TILE_DUMP_FIELDS])

            try:
                rows_by_enemy[enemy].extend(evaluate_bot_state(
                    bot, player_map, enemy, turn, export.generals[enemy],
                    valid_loaded, '', False,
                    expected_dist_override=expected_dist,
                    tile_sink=sink,
                    allow_empty_candidates=True))
            except Exception:
                error_by_enemy[enemy] += 1
                logbook.error(
                    f'{export.replay_id} p{perspective}v{enemy} t{turn} '
                    f'live eval failed:\n{traceback.format_exc()}')
                if strict:
                    raise

    sim_host.run_between_turns(evaluate_this_turn)
    sim_turns = total_turns + 4
    if max_turns is not None:
        sim_turns = min(sim_turns, max_turns)
    winner = sim_host.run_sim(run_real_time=False, turns=sim_turns)

    results: typing.List[GameResult] = []
    for enemy in enemies:
        notes: typing.List[str] = []
        if winner is not None:
            notes.append(f'winner=p{winner}')
        name = (
            f'{export.replay_id}__p{perspective}v{enemy}'
            if multi_enemy else game_name)
        true_xy = export.generals[enemy]
        results.append(GameResult(
            name, export.replay_id, perspective, enemy,
            true_xy[0], true_xy[1], 0, rows_by_enemy[enemy],
            known_by_enemy[enemy], error_by_enemy[enemy], notes))
    return results


# ---------------------------------------------------------------------------
# shard merging
# ---------------------------------------------------------------------------


def merge_shards(out_dir: Path) -> None:
    """Concatenate per-shard metrics/games CSVs and rebuild reports."""
    # Tile dumps concatenate verbatim (header stripped from all but the first).
    tile_out = out_dir / 'general_prediction_tiles.csv'
    wrote_tile_header = tile_out.exists() and tile_out.stat().st_size > 0
    for shard_dir in sorted(out_dir.glob('shard_*')):
        shard_tiles = shard_dir / 'general_prediction_tiles.csv'
        if not shard_tiles.exists():
            continue
        with open(shard_tiles, newline='', encoding='utf-8') as f:
            reader = csv.reader(f)
            next(reader, None)
            with open(tile_out, 'a', newline='', encoding='utf-8') as dst:
                writer = csv.writer(dst)
                if not wrote_tile_header:
                    writer.writerow(
                        ['replay_id', 'perspective', 'enemy', 'turn',
                         'x', 'y', 'is_truth'] + TILE_DUMP_FIELDS)
                    wrote_tile_header = True
                writer.writerows(reader)

    games: typing.List[GameResult] = []
    games_by_name: typing.Dict[str, GameResult] = {}
    for shard_dir in sorted(out_dir.glob('shard_*')):
        mcsv = shard_dir / 'general_prediction_metrics.csv'
        gcsv = shard_dir / 'general_prediction_games.csv'
        if not mcsv.exists() or not gcsv.exists():
            continue
        gmeta: typing.Dict[str, typing.Dict[str, str]] = {}
        with open(gcsv, newline='', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                gmeta[row['game']] = row
        with open(mcsv, newline='', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for r in reader:
                gname = r['game']
                if gname not in games_by_name:
                    meta = gmeta.get(gname, {})
                    g = GameResult(
                        game=gname,
                        replay_id=r['replay_id'],
                        player_index=int(meta.get('player_index', -1)),
                        enemy_index=int(meta.get('enemy_index', -1)),
                        true_x=int(meta.get('true_x', -1)),
                        true_y=int(meta.get('true_y', -1)),
                        unverified=int(meta.get('unverified', 0)),
                        rows=[],
                        known_general_turns=int(meta.get('known_general_turns', 0)),
                        error_turns=int(meta.get('error_turns', 0)),
                        notes=meta.get('notes', '').split('; ') if meta.get('notes') else [])
                    games_by_name[gname] = g
                    games.append(g)
                if r['metric'] == '__error__':
                    continue
                g = games_by_name[gname]
                g.rows.append(MetricRow(
                    turn=int(r['turn']), metric=r['metric'],
                    max_val=_f(r['max_val']), argmax_count=int(r['argmax_count'] or 0),
                    closest=_i(r['closest']), furthest=_i(r['furthest']),
                    argmax_avg=_f(r['argmax_avg']),
                    true_val=_f(r['true_val']), pred_val=_f(r['pred_val']),
                    true_in_argmax=_f(r['true_in_argmax']),
                    true_rank=_f(r['true_rank']),
                    candidates=int(r['candidates'] or 0),
                    valid_serialized=int(r['valid_serialized'] or 0),
                    valid_loaded=int(r['valid_loaded'] or 0),
                    emg_sources=int(r['emg_sources'] or 0),
                    expected_dist=_i(r['expected_dist']),
                    pred_x=int(r['pred_x'] or -1), pred_y=int(r['pred_y'] or -1),
                    pred_dist=_i(r['pred_dist']),
                    true_x=int(r['true_x']), true_y=int(r['true_y']),
                    true_in_valid=_f(r['true_in_valid']) or 0.0,
                    unverified=int(r['unverified'] or 0), error=r['error']))
    args = Args(
        scan_root='replay-sim', scan_extra=[], out=str(out_dir), max_games=0,
        min_emergences=MIN_EMERGENCES, min_valid_positions=MIN_VALID_POSITIONS,
        second_half_after=SECOND_HALF_AFTER, turn_stride=1,
        game_filter='', generals_events_repo='', strict=False)
    write_outputs(games, [], args, out_dir)
    logbook.info(f'merged {len(games)} perspective-games into {out_dir}')


def _f(v: str) -> float | None:
    if v in ('', 'None'):
        return None
    return float(v)


def _i(v: str) -> int | None:
    if v in ('', 'None'):
        return None
    return int(float(v))


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def main(argv: typing.Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Replay .gior games through the sim and grade live '
                    'general-prediction metrics per perspective.')
    parser.add_argument('--usernames', default='EklipZ',
                        help='comma-separated usernames to fetch 1v1 replays for')
    parser.add_argument('--count', type=int, default=300,
                        help='target number of replays')
    parser.add_argument('--min-turns', type=int, default=200,
                        help='minimum replay turn count to accept')
    parser.add_argument('--min-emergences', type=int, default=MIN_EMERGENCES,
                        help='minimum enemy emergence sources to evaluate a '
                             'turn (lower for FFA: per-enemy contact is '
                             'sparser than 1v1)')
    parser.add_argument('--min-valid', type=int, default=MIN_VALID_POSITIONS,
                        help='minimum loaded valid positions to evaluate a '
                             'turn')
    parser.add_argument('--server', default='na')
    parser.add_argument('--out', default=str(DEFAULT_OUTPUT_ROOT))
    parser.add_argument('--replay-ids', default='',
                        help='comma-separated explicit ids (skips fetching)')
    parser.add_argument('--manifest', default='',
                        help='file with one replay id per line (skips fetching)')
    parser.add_argument('--exports-dir', default='',
                        help='directory holding <id>/{start.txtmap,moves.json,'
                             'replay.gior} export caches — e.g. the committed '
                             'LiveGameAnalysis/ReplayFixtures dir (missing '
                             'replays still export into it)')
    parser.add_argument('--shard', default='',
                        help='k/n — process only the k-th slice of replays')
    parser.add_argument('--perspectives', default='0,1',
                        help="which player seats to evaluate ('0,1' or 'all')")
    parser.add_argument('--modes', default='1v1',
                        help="comma-separated replay types to accept "
                             "('1v1', 'classic', ...)")
    parser.add_argument('--strict', action='store_true')
    parser.add_argument('--tile-dump', action='store_true',
                        help='also write general_prediction_tiles.csv with '
                             'per-candidate raw metric values for '
                             'elimination-rule analysis')
    parser.add_argument('--merge', default='',
                        help='merge shard_* dirs under this out dir and exit')
    ns = parser.parse_args(argv)

    if ns.merge:
        merge_shards(Path(ns.merge))
        return 0

    out_dir = Path(ns.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    logbook.FileHandler(
        str(out_dir / 'scan.log'), level=logbook.INFO, mode='w', bubble=True
    ).push_application()
    logbook.StreamHandler(
        sys.stdout, level=logbook.INFO,
        filter=lambda record, _h: record.channel == LOG_CHANNEL, bubble=True
    ).push_application()

    shard_k, shard_n = 0, 1
    if ns.shard:
        shard_k, shard_n = (int(x) for x in ns.shard.split('/'))
        out_dir = out_dir / f'shard_{shard_k}'
        out_dir.mkdir(parents=True, exist_ok=True)

    if ns.replay_ids:
        replay_ids = [r.strip() for r in ns.replay_ids.split(',') if r.strip()]
        turns_hint = {}
    elif ns.manifest:
        replay_ids = [
            l.strip() for l in Path(ns.manifest).read_text().splitlines()
            if l.strip()]
        turns_hint = {}
    else:
        usernames = [u.strip() for u in ns.usernames.split(',') if u.strip()]
        replay_ids = fetch_replay_ids(
            usernames, ns.count, ns.min_turns, ns.server,
            modes=set(m.strip() for m in ns.modes.split(',') if m.strip()))
        turns_hint = {}
    if shard_n > 1:
        replay_ids = replay_ids[shard_k::shard_n]

    logbook.info(
        f'replay scan: {len(replay_ids)} replays, shard {shard_k}/{shard_n}, '
        f'out={out_dir}')

    tile_dump_file = None
    if ns.tile_dump:
        tile_dump_file = open(
            out_dir / 'general_prediction_tiles.csv', 'w', newline='',
            encoding='utf-8')
        csv.writer(tile_dump_file).writerow(
            ['replay_id', 'perspective', 'enemy', 'turn', 'x', 'y', 'is_truth']
            + TILE_DUMP_FIELDS)

    games: typing.List[GameResult] = []
    skipped: typing.List[typing.Tuple[str, str]] = []
    accepted_modes = set(m.strip() for m in ns.modes.split(',') if m.strip())
    for i, rid in enumerate(replay_ids):
        export_dir = (
            Path(ns.exports_dir) / rid if ns.exports_dir
            else Path(ns.out) / 'exports' / rid)
        export = export_replay(rid, export_dir, ns.server, 0)
        if export is None:
            skipped.append((rid, 'export failed'))
            continue
        if export.mode not in accepted_modes:
            skipped.append((rid, f'mode={export.mode}'))
            continue
        if len(export.generals) < 2:
            skipped.append((rid, 'missing generals'))
            continue
        if ns.perspectives == 'all':
            perspectives = sorted(export.generals)
        else:
            perspectives = [int(x) for x in ns.perspectives.split(',')]
        for p in perspectives:
            if p not in export.generals:
                continue
            try:
                results = run_perspective(
                    export, p, ns.strict, tile_dump_file,
                    min_emergences=ns.min_emergences,
                    min_valid=ns.min_valid)
            except Exception:
                logbook.error(
                    f'{rid} p{p} sim crashed:\n{traceback.format_exc()}')
                skipped.append((f'{rid}__p{p}', 'sim crash'))
                if ns.strict:
                    raise
                continue
            games.extend(results)
            for result in results:
                logbook.info(
                    f'[{i + 1}/{len(replay_ids)}] {rid} {result.game}: '
                    f'{len({r.turn for r in result.rows})} turns, '
                    f'{result.error_turns} errs')

    if tile_dump_file is not None:
        tile_dump_file.close()
    args = Args(
        scan_root='replay-sim', scan_extra=[], out=str(out_dir), max_games=0,
        min_emergences=ns.min_emergences,
        min_valid_positions=ns.min_valid,
        second_half_after=SECOND_HALF_AFTER, turn_stride=1,
        game_filter='', generals_events_repo='', strict=ns.strict)
    write_outputs(games, skipped, args, out_dir)
    logbook.info(
        f'done: {len(games)} perspective-games, '
        f'{sum(len({r.turn for r in g.rows}) for g in games)} turns evaluated, '
        f'{len(skipped)} skipped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
