"""Scan recent live game logs for turns that over-limited an enemy general position.

For every recent grouped game folder, dumps (or reuses cached) the replay true
map once via ReplayTools/ReplayTxtmapDump.js to obtain each enemy player's true
general coordinates (orientation-verified against our own general), then walks
every turn's bot txtmap footer to detect:

  1. Any turn where the true enemy general tile became invalid (1 -> 0) or
     started invalid (turn 1) in `{char}ValidGeneralPos` while the enemy was
     alive and their general had not yet been discovered.
  2. Any turn where an over-elimination reset occurred (`valid_count` jumped up,
     `{char}SoftGenElimDisabled` flipped 0 -> 1, or recorded emergence limits
     bumped) or a wrong fog tile was force-pinned as `{char}General`.
  3. Optional fast log scan for `UNDEREST OppTrack`, `BC emgnce ... CONF WITHIN`,
     and `over elimination` lines, even when the true general survived.

For each detected incident, indexes the game's `_*.txt` log on that exact turn
via `GameLogIndex` to classify which subsystem caused the over-limit
(OpponentTracker concrete emergence, ArmyTracker sheer-standing-army limiter,
launch/tile-count limiter, re-limit after terrain reveal, soft-elim, or spawn
fairness) and writes both a CSV summary and a detailed turn-log report.

Usage (from repo root):
  .\\.venv\\Scripts\\python.exe LiveGameAnalysis\\ScanRecentGamesForOverLimiting.py --max-games 50 --out ./scratch/over_limiting_scan
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import subprocess
import sys
import typing
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import logbook

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from base.client.map import PLAYER_CHAR_BY_INDEX
from LiveGameAnalysis.GameLogIndex import GameLogIndex
from LiveGameAnalysis.ScanRecentGamesForGeneralPrediction import (
    REPLAY_DUMP_CACHE_ROOT,
    TRUMAP_DUMP_TIMEOUT_S,
    detect_replay_server,
    parse_footer,
    parse_xy,
    read_run_config,
    replay_dump_cache_folder,
    truemap_scoreboard_matches,
)

LOG_CHANNEL = 'over-limit-scan'
LOGGER = logbook.Logger(LOG_CHANNEL)
DEFAULT_OUTPUT_ROOT = Path(r'C:\cascade-debug-output\generals-bot\over-limiting-scan')

_RE_BC_EMGNCE = re.compile(
    r'BC emgnce (?P<emg>-?\d+) VS teamTotalFogEmergenceEst (?P<est>-?\d+)\+cityWaste(?P<waste>-?\d+), '
    r'CONF WITHIN (?P<dist>\d+) general limit to (?P<x>\d+),(?P<y>\d+)')
_RE_UNDEREST = re.compile(
    r'UNDEREST OppTrack BY (?P<by>-?\d+)!')
_RE_WHOO_LIMIT = re.compile(
    r'WHOO LIMITING(?: PLAYER (?P<player>\d+))? GENERAL BY (?P<dist>\d+)'
    r'(?: from (?P<fx>\d+),(?P<fy>\d+)(?: \(tile was (?P<tx>\d+),(?P<ty>\d+)\))?'
    r'| BASED ON SHEER STANDING ARMY EMERGENCE AT (?P<ax>\d+),(?P<ay>\d+))')
_RE_ARMY_IN_FOG_ADJ = re.compile(
    r'general limiter adjusted from armyInFog (?P<orig>-?\d+) to (?P<adj>-?\d+)')
_RE_GEN_LIMITER = re.compile(
    r'running a gen position limiter for p(?P<player>\d+) from (?P<x>\d+),(?P<y>\d+) distance (?P<dist>\d+)')
_RE_NEW_ELIM = re.compile(
    r'including new elim p(?P<player>\d+) (?P<x>\d+),(?P<y>\d+) at dist (?P<dist>\d+) which eliminated (?P<elims>\d+)')
_RE_RE_ELIM = re.compile(
    r'RE-eliminating p(?P<player>\d+) t(?P<x>\d+),(?P<y>\d+) d(?P<dist>\d+), perfectCity(?P<perfect>True|False)')
_RE_SOFT_ELIM = re.compile(
    r'SOFT_GEN_ELIM p(?P<player>\d+) t(?P<turn>\d+): eliminated (?P<cnt>\d+)')
_RE_OVER_ELIM_RESET = re.compile(
    r'having to reset general valid positions for p(?P<player>\d+) due to over elimination'
    r'|over-elimination reset restored')
_RE_OVER_ELIM_PIN = re.compile(
    r'GENDIAG OVER-ELIM PIN t(?P<turn>\d+): generals\[(?P<player>\d+)\]=(?P<x>\d+),(?P<y>\d+)'
    r'|SETTING THE ONLY VALID REMAINING TILE TO BE GENERAL (?P<sx>\d+),(?P<sy>\d+) for player p(?P<sp>\d+)')

_INCIDENT_LOG_KEYWORDS: typing.Tuple[str, ...] = (
    'BC emgnce',
    'UNDEREST OppTrack',
    'WHOO LIMITING',
    'general limiter adjusted',
    'running a gen position limiter',
    'including new elim',
    'RE-eliminating',
    'SOFT_GEN_ELIM',
    'over elimination',
    'over-elimination',
    'SETTING THE ONLY VALID',
    'GENDIAG OVER-ELIM PIN',
    'extended tile dist limit',
    'oppTracker _handle_emergences',
    'E+:',
    'FogCheck:',
    'tile_discovered_neutral',
    'EH: Tile discovered',
    'EH: Tile captured',
    'bypassing',
    'spawn_fairness',
    'eliminate_negative_spawn_fairness',
)


@dataclass(slots=True)
class ScanArgs:
    """CLI options controlling the over-limiting scan."""

    scan_root: str
    folders: typing.List[str]
    out: str
    max_games: int
    game_filter: str
    modes: typing.Set[str]
    generals_events_repo: str
    include_near_misses: bool


@dataclass(slots=True)
class OverLimitIncident:
    """One detected over-limiting (or reset/wrong-pin/near-miss) event."""

    game: str
    replay_id: str
    mode: str
    enemy_index: int
    enemy_char: str
    enemy_name: str
    turn: int
    incident_kind: str
    cause: str
    true_x: int
    true_y: int
    prev_valid_cnt: int
    new_valid_cnt: int
    soft_at_true: int
    soft_disabled: int
    invalid_turns: int
    restored_turn: int
    wrong_pin_xy: str
    underest_by: int | None
    ot_fog_avail: int | None
    ot_fog_avail_true: int | None
    ot_fog_city: int | None
    ot_prev_fog_avail: int | None
    ot_prev_fog_avail_true: int | None
    ot_prev_fog_city: int | None
    ot_tcs: str
    enemy_score: int | None
    enemy_tiles: int | None
    enemy_cities: int | None
    army_in_fog_orig: int | None
    army_in_fog_adj: int | None
    limit_tile: str
    limit_dist: int | None
    true_manhattan_from_limit: int | None
    emergence_amt: int | None
    key_log_line: str
    matched_lines: typing.List[str] = field(default_factory=list)


@dataclass(slots=True)
class GameScanSummary:
    """Per-game scan outcome."""

    game: str
    replay_id: str
    mode: str
    turns_scanned: int
    enemies_checked: int
    incidents: typing.List[OverLimitIncident]
    near_misses: typing.List[OverLimitIncident]
    skip_reason: str
    has_general_trade: bool = False
    unverified_truemap: bool = False
    log_has_underest: bool = False
    log_has_bc_emgnce: bool = False
    log_has_over_elim_reset: bool = False


def parse_board_dimensions(txtmap_path: Path) -> typing.Tuple[int, int]:
    """Read board (width, height) from a txtmap file."""
    lines = txtmap_path.read_text(encoding='utf-8', errors='replace').splitlines()
    if not lines:
        return (0, 0)
    footer = parse_footer(txtmap_path)
    height = 0
    for line in lines[1:]:
        if line.startswith('|'):
            break
        height += 1
    for char in PLAYER_CHAR_BY_INDEX:
        valid_str = footer.get(f'{char}ValidGeneralPos', '')
        if valid_str and height > 0 and len(valid_str) % height == 0:
            return (len(valid_str) // height, height)
    width = max(0, lines[0].count('|') - 1)
    return (width, height)


def parse_all_generals_from_truemap(true_path: Path) -> typing.Dict[int, typing.Tuple[int, int]]:
    """Return {player_index: (x, y)} for every player general present in a truemap."""
    result: typing.Dict[int, typing.Tuple[int, int]] = {}
    footer = parse_footer(true_path)
    for idx, char in enumerate(PLAYER_CHAR_BY_INDEX):
        xy = parse_xy(footer.get(f'{char}General', ''))
        if xy is not None:
            result[idx] = xy
    if result:
        return result

    lines = true_path.read_text(encoding='utf-8', errors='replace').splitlines()
    if not lines:
        return result
    width_row = lines[0]
    parts = width_row.split('|')
    if len(parts) < 2:
        return result
    cell_width = len(parts[1]) + 1
    indent = len(width_row) - len(width_row.lstrip())
    char_to_idx = {ch: idx for idx, ch in enumerate(PLAYER_CHAR_BY_INDEX)}
    y = 0
    for line in lines[1:]:
        if line.startswith('|'):
            break
        if indent:
            line = line[indent:]
        for x in range(len(line) // cell_width):
            cell = line[x * cell_width:(x + 1) * cell_width].strip()
            if cell.endswith('D'):
                cell = cell[:-1]
            if not cell:
                continue
            p_idx = char_to_idx.get(cell[0], -1)
            if p_idx >= 0 and 'G' in cell[1:]:
                result[p_idx] = (x, y)
        y += 1
    return result


def acquire_truemap_for_game(
    folder: Path,
    replay_id: str,
    player_index: int,
    reference_txtmap: Path,
    reference_turn: int,
    reference_footer: typing.Dict[str, str],
    generals_events_repo: str,
) -> typing.Tuple[Path | None, bool, str]:
    """Dump or reuse a cached truemap for a game without writing into the log folder."""
    cache_dir = REPLAY_DUMP_CACHE_ROOT / replay_id
    # Reuse any existing cached truemap whose orientation matches our general.
    our_char = PLAYER_CHAR_BY_INDEX[player_index]
    expected_our_gen = parse_xy(reference_footer.get(f'{our_char}General', ''))
    if cache_dir.is_dir():
        for existing in sorted(cache_dir.glob('*.truemap.txtmap')):
            gens = parse_all_generals_from_truemap(existing)
            if expected_our_gen is None or gens.get(player_index) == expected_our_gen:
                if len(gens) >= 2:
                    return (existing, False, f'cached:{existing.name}')

    true_path = cache_dir / f'{reference_txtmap.stem}.truemap.txtmap'
    legacy_true = reference_txtmap.with_name(f'{reference_txtmap.stem}.truemap.txtmap')
    if legacy_true.exists():
        gens = parse_all_generals_from_truemap(legacy_true)
        if expected_our_gen is None or gens.get(player_index) == expected_our_gen:
            return (legacy_true, False, 'cached:legacy')

    node = shutil.which('node')
    if node is None:
        return (None, False, 'node not on PATH')
    dumper = REPOSITORY_ROOT / 'ReplayTools' / 'ReplayTxtmapDump.js'
    if not dumper.exists():
        return (None, False, f'missing {dumper}')

    cache_folder = replay_dump_cache_folder(replay_id)
    gior = cache_folder / f'{replay_id}.gior'
    legacy_gior = folder / f'{replay_id}.gior'
    cmd: typing.List[str] = [node, str(dumper)]
    if gior.exists():
        cmd += ['--replay-file', str(gior)]
    elif legacy_gior.exists():
        cmd += ['--replay-file', str(legacy_gior)]
    else:
        cmd += [
            '--replay-id', replay_id,
            '--server', detect_replay_server(folder),
            '--save-replay', str(gior),
        ]
    cmd += [
        '--turn', str(reference_turn),
        '--player-index', str(player_index),
        '--out', str(true_path),
        '--copy-data-from', str(reference_txtmap),
    ]
    if generals_events_repo:
        cmd += ['--generals-events-repo', generals_events_repo]

    run = subprocess.run(cmd, capture_output=True, text=True, timeout=TRUMAP_DUMP_TIMEOUT_S)
    if run.returncode == 0 and true_path.exists():
        return (true_path, False, 'dumped')

    run2 = subprocess.run(
        cmd + ['--no-verify'], capture_output=True, text=True, timeout=TRUMAP_DUMP_TIMEOUT_S)
    if run2.returncode != 0 or not true_path.exists():
        err_tail = (run2.stderr or run.stderr or '')[-240:].replace('\n', ' ')
        return (None, False, f'dump failed rc={run2.returncode}: {err_tail}')
    if not truemap_scoreboard_matches(reference_footer, true_path):
        true_path.unlink()
        return (None, False, 'unverified truemap rejected (scoreboard mismatch)')
    return (true_path, True, 'dumped --no-verify')


def parse_unelim_dict(raw: str, width: int) -> typing.Dict[typing.Tuple[int, int], int]:
    """Parse `{char}UneliminatedEmergences` CSV into `{(x, y): dist}`."""
    out: typing.Dict[typing.Tuple[int, int], int] = {}
    if not raw or width <= 0:
        return out
    for idx, tok in enumerate(raw.split(',')):
        tok = tok.strip()
        if tok:
            out[(idx % width, idx // width)] = int(tok)
    return out


def parse_opt_int(footer: typing.Dict[str, str], key: str) -> int | None:
    """Parse an optional integer footer value."""
    val = footer.get(key, '')
    if not val:
        return None
    return int(val)


def fast_scan_log_flags(folder: Path) -> typing.Tuple[bool, bool, bool, bool]:
    """Quick byte-level check on `_*.txt` for UNDEREST, BC emgnce, over-elim reset, general trade."""
    log_files = sorted(folder.glob('_*.txt'))
    if len(log_files) != 1:
        return (False, False, False, False)
    data = log_files[0].read_bytes()
    return (
        b'UNDEREST OppTrack' in data,
        b'BC emgnce ' in data,
        b'due to over elimination' in data or b'over-elimination reset restored' in data,
        b'handle_general_trade' in data or b'general_trade' in data and b'general_trade=None' not in data,
    )


def extract_turn_diagnostic_lines(log_index: GameLogIndex, turn: int) -> typing.List[str]:
    """Extract general-limiting and opponent-tracker lines from a specific turn block."""
    if turn not in log_index.turns:
        return []
    matched: typing.List[str] = []
    for raw_line in log_index.get_turn_lines(turn):
        if any(kw in raw_line for kw in _INCIDENT_LOG_KEYWORDS):
            matched.append(raw_line.strip())
    return matched


def classify_incident_from_lines(
    incident: OverLimitIncident,
    matched_lines: typing.List[str],
    prev_unelim: typing.Dict[typing.Tuple[int, int], int],
    cur_unelim: typing.Dict[typing.Tuple[int, int], int],
) -> None:
    """Populate cause, parsed limiter parameters, and key log line on `incident`."""
    incident.matched_lines = matched_lines
    p_idx = incident.enemy_index

    bc_match: re.Match[str] | None = None
    bc_line = ''
    underest_by: int | None = None
    whoo_matches: typing.List[typing.Tuple[re.Match[str], str]] = []
    adj_matches: typing.List[re.Match[str]] = []
    gen_lim_matches: typing.List[typing.Tuple[re.Match[str], str]] = []
    new_elim_matches: typing.List[typing.Tuple[re.Match[str], str]] = []
    re_elim_lines: typing.List[str] = []
    soft_elim_line = ''
    extended_tile_line = ''
    over_elim_pin_line = ''
    over_elim_reset_line = ''

    for line in matched_lines:
        m_u = _RE_UNDEREST.search(line)
        if m_u is not None:
            val = int(m_u.group('by'))
            if underest_by is None or val > underest_by:
                underest_by = val

        m_bc = _RE_BC_EMGNCE.search(line)
        if m_bc is not None:
            bc_match = m_bc
            bc_line = line

        m_w = _RE_WHOO_LIMIT.search(line)
        if m_w is not None:
            mp = m_w.group('player')
            if mp is None or int(mp) == p_idx:
                whoo_matches.append((m_w, line))

        m_a = _RE_ARMY_IN_FOG_ADJ.search(line)
        if m_a is not None:
            adj_matches.append(m_a)

        m_gl = _RE_GEN_LIMITER.search(line)
        if m_gl is not None and int(m_gl.group('player')) == p_idx:
            gen_lim_matches.append((m_gl, line))

        m_ne = _RE_NEW_ELIM.search(line)
        if m_ne is not None and int(m_ne.group('player')) == p_idx:
            new_elim_matches.append((m_ne, line))

        m_re = _RE_RE_ELIM.search(line)
        if m_re is not None and int(m_re.group('player')) == p_idx:
            re_elim_lines.append(line)

        m_se = _RE_SOFT_ELIM.search(line)
        if m_se is not None and int(m_se.group('player')) == p_idx:
            soft_elim_line = line

        if 'extended tile dist limit' in line:
            extended_tile_line = line

        m_pin = _RE_OVER_ELIM_PIN.search(line)
        if m_pin is not None:
            pin_p = int(m_pin.group('player') or m_pin.group('sp'))
            if pin_p == p_idx:
                over_elim_pin_line = line

        if _RE_OVER_ELIM_RESET.search(line) is not None:
            over_elim_reset_line = line

    incident.underest_by = underest_by
    if adj_matches:
        last_adj = adj_matches[-1]
        incident.army_in_fog_orig = int(last_adj.group('orig'))
        incident.army_in_fog_adj = int(last_adj.group('adj'))

    # Determine which new/tightened unelim event actually excluded (true_x, true_y) by Manhattan lower bound
    # or by matching the limiter lines emitted this turn.
    tightened_unelim: typing.List[typing.Tuple[int, int, int]] = []
    for (ux, uy), udist in cur_unelim.items():
        prev_d = prev_unelim.get((ux, uy))
        if prev_d is None or udist < prev_d:
            tightened_unelim.append((ux, uy, udist))

    def set_limit_info(lx: int, ly: int, ldist: int) -> None:
        incident.limit_tile = f'{lx},{ly}'
        incident.limit_dist = ldist
        incident.true_manhattan_from_limit = abs(incident.true_x - lx) + abs(incident.true_y - ly)

    if incident.incident_kind == 'WRONG_PIN':
        incident.cause = 'OVER_ELIM_WRONG_PIN'
        incident.key_log_line = over_elim_pin_line or (matched_lines[0] if matched_lines else '')
        return

    if incident.incident_kind == 'OVER_ELIM_RESET':
        incident.cause = 'OVER_ELIM_RESET'
        incident.key_log_line = over_elim_reset_line or bc_line or (matched_lines[0] if matched_lines else '')
        if bc_match is not None:
            set_limit_info(int(bc_match.group('x')), int(bc_match.group('y')), int(bc_match.group('dist')))
            incident.emergence_amt = int(bc_match.group('emg'))
        return

    # Turn 1 invalid before any emergences
    if incident.turn == 1:
        if incident.soft_at_true == 1:
            incident.cause = 'SOFT_GEN_ELIM_FAIR3_T1'
            incident.key_log_line = soft_elim_line
        else:
            incident.cause = 'SPAWN_FAIRNESS_OR_MIN_DIST_T1'
            incident.key_log_line = matched_lines[0] if matched_lines else 'invalid at turn 1 (not soft-elim)'
        return

    # Check if soft-elim killed the true general on this turn
    if incident.soft_at_true == 1 and soft_elim_line:
        incident.cause = 'SOFT_GEN_ELIM_EMG'
        incident.key_log_line = soft_elim_line
        return

    # Check OpponentTracker concrete emergence (`BC emgnce ... CONF WITHIN`) and
    # ArmyTracker sheer standing army (`WHOO LIMITING`). Both can fire on the
    # same turn; record which one actually eliminated (vs got bypassed) and flag
    # when both attempted impossible limits.
    bc_impossible = False
    if bc_match is not None:
        bx = int(bc_match.group('x'))
        by = int(bc_match.group('y'))
        bdist = int(bc_match.group('dist'))
        bc_impossible = abs(incident.true_x - bx) + abs(incident.true_y - by) > bdist

    whoo_impossible_entry: typing.Tuple[re.Match[str], str] | None = None
    for wm, wline in whoo_matches:
        wx = int(wm.group('fx') or wm.group('ax'))
        wy = int(wm.group('fy') or wm.group('ay'))
        wdist = int(wm.group('dist'))
        if abs(incident.true_x - wx) + abs(incident.true_y - wy) > wdist:
            whoo_impossible_entry = (wm, wline)
            break

    if bc_match is not None and whoo_impossible_entry is not None:
        bx = int(bc_match.group('x'))
        by = int(bc_match.group('y'))
        bdist = int(bc_match.group('dist'))
        wm, wline = whoo_impossible_entry
        wx = int(wm.group('fx') or wm.group('ax'))
        wy = int(wm.group('fy') or wm.group('ay'))
        wdist = int(wm.group('dist'))
        incident.emergence_amt = int(bc_match.group('emg'))
        if bc_impossible:
            set_limit_info(wx, wy, min(wdist, bdist))
            incident.cause = 'BOTH_AT_SHEER_AND_OT_BC_UNDEREST' if (underest_by and underest_by > 0) else 'BOTH_AT_SHEER_AND_OT_BC'
            incident.key_log_line = f'{wline}  ||  {bc_line}'
            return
        set_limit_info(wx, wy, wdist)
        incident.cause = 'AT_SHEER_STANDING_ARMY_OT_ADJUSTED' if adj_matches else 'AT_SHEER_STANDING_ARMY'
        incident.key_log_line = wline
        return

    if bc_match is not None:
        bx = int(bc_match.group('x'))
        by = int(bc_match.group('y'))
        bdist = int(bc_match.group('dist'))
        bemg = int(bc_match.group('emg'))
        set_limit_info(bx, by, bdist)
        incident.emergence_amt = bemg
        bc_tightened = any((ux, uy) == (bx, by) and ud == bdist for ux, uy, ud in tightened_unelim)
        if bc_tightened or bc_impossible or not whoo_matches:
            if underest_by is not None and underest_by > 0:
                incident.cause = 'OT_CONCRETE_EMERGENCE_UNDEREST'
            else:
                incident.cause = 'OT_CONCRETE_EMERGENCE'
            incident.key_log_line = bc_line
            return

    # Check ArmyTracker sheer standing army limiter (`WHOO LIMITING`)
    if whoo_matches:
        wm, wline = whoo_impossible_entry if whoo_impossible_entry is not None else whoo_matches[-1]
        wx = int(wm.group('fx') or wm.group('ax'))
        wy = int(wm.group('fy') or wm.group('ay'))
        wdist = int(wm.group('dist'))
        set_limit_info(wx, wy, wdist)
        if adj_matches:
            incident.cause = 'AT_SHEER_STANDING_ARMY_OT_ADJUSTED'
        else:
            incident.cause = 'AT_SHEER_STANDING_ARMY'
        incident.key_log_line = wline
        return

    # Check ArmyTracker launch/tilecount limiter
    if gen_lim_matches:
        gm, gline = gen_lim_matches[-1]
        set_limit_info(int(gm.group('x')), int(gm.group('y')), int(gm.group('dist')))
        incident.cause = 'AT_LAUNCH_OR_TILECOUNT_LIMITER'
        incident.key_log_line = gline
        return

    # Check extended tile dist limit
    if extended_tile_line:
        incident.cause = 'AT_EXTENDED_TILE_DIST'
        incident.key_log_line = extended_tile_line
        return

    # Check re-limit after terrain discovery (existing unelim now fails to reach true gen)
    if re_elim_lines:
        incident.cause = 'AT_RE_LIMIT_AFTER_TERRAIN_REVEAL'
        incident.key_log_line = re_elim_lines[0]
        m_re = _RE_RE_ELIM.search(re_elim_lines[0])
        if m_re is not None:
            set_limit_info(int(m_re.group('x')), int(m_re.group('y')), int(m_re.group('dist')))
        return

    # Fallback: check new_elim_matches or soft_at_true
    if new_elim_matches:
        nm, nline = new_elim_matches[-1]
        set_limit_info(int(nm.group('x')), int(nm.group('y')), int(nm.group('dist')))
        incident.cause = 'OTHER_NEW_ELIM'
        incident.key_log_line = nline
        return

    if incident.soft_at_true == 1:
        incident.cause = 'SOFT_GEN_ELIM_UNKNOWN'
        incident.key_log_line = soft_elim_line or (matched_lines[0] if matched_lines else '')
        return

    incident.cause = 'UNKNOWN'
    incident.key_log_line = matched_lines[0] if matched_lines else ''


def get_enemy_players_and_teams(
    first_footer: typing.Dict[str, str],
    player_index: int,
) -> typing.Tuple[typing.List[int], typing.Dict[int, int]]:
    """Return (enemy_player_indices, team_by_player)."""
    teams_raw = first_footer.get('teams', '')
    team_by_player: typing.Dict[int, int] = {}
    if teams_raw:
        for idx, tok in enumerate(teams_raw.split(',')):
            tok = tok.strip()
            if tok:
                team_by_player[idx] = int(tok)

    num_players = 0
    for idx, char in enumerate(PLAYER_CHAR_BY_INDEX):
        if f'{char}Tiles' in first_footer:
            num_players = idx + 1
    num_players = max(num_players, len(team_by_player), player_index + 1)
    for idx in range(num_players):
        if idx not in team_by_player:
            team_by_player[idx] = idx

    our_team = team_by_player[player_index]
    enemies = [idx for idx in range(num_players) if team_by_player[idx] != our_team]
    return (enemies, team_by_player)


def scan_game_folder(
    folder: Path,
    args: ScanArgs,
    generals_events_repo: str,
) -> GameScanSummary:
    """Scan all turns of one grouped game folder for enemy-general over-limiting."""
    replay_id = folder.name.rsplit('---', 1)[-1]
    txtmaps = sorted(
        (p for p in folder.glob('*.txtmap') if p.stem.isdigit()),
        key=lambda p: int(p.stem))
    if not txtmaps:
        return GameScanSummary(folder.name, replay_id, '', 0, 0, [], [], 'no txtmaps')

    first_footer = parse_footer(txtmaps[0])
    mode = first_footer.get('mode', '').lower()
    if args.modes and mode not in args.modes:
        return GameScanSummary(folder.name, replay_id, mode, 0, 0, [], [], f'mode={mode} filtered')

    player_index = int(first_footer.get('player_index', '0') or '0')
    our_char = PLAYER_CHAR_BY_INDEX[player_index]
    width, height = parse_board_dimensions(txtmaps[0])
    if width <= 0 or height <= 0:
        return GameScanSummary(folder.name, replay_id, mode, 0, 0, [], [], 'invalid board dimensions')

    enemies, team_by_player = get_enemy_players_and_teams(first_footer, player_index)
    if not enemies:
        return GameScanSummary(folder.name, replay_id, mode, 0, 0, [], [], 'no enemies found')

    # Dump truemap at earliest txtmap turn so all initial generals exist.
    first_turn = int(first_footer.get('turn', txtmaps[0].stem) or txtmaps[0].stem)
    true_path, unverified, note = acquire_truemap_for_game(
        folder, replay_id, player_index, txtmaps[0], first_turn, first_footer, generals_events_repo)
    if true_path is None and len(txtmaps) > 1:
        mid_path = txtmaps[len(txtmaps) // 2]
        mid_footer = parse_footer(mid_path)
        mid_turn = int(mid_footer.get('turn', mid_path.stem) or mid_path.stem)
        true_path, unverified, note = acquire_truemap_for_game(
            folder, replay_id, player_index, mid_path, mid_turn, mid_footer, generals_events_repo)
    if true_path is None:
        return GameScanSummary(folder.name, replay_id, mode, 0, 0, [], [], f'no truemap: {note}')

    true_generals = parse_all_generals_from_truemap(true_path)
    our_bot_gen = parse_xy(first_footer.get(f'{our_char}General', ''))
    if our_bot_gen is not None and true_generals.get(player_index) != our_bot_gen:
        return GameScanSummary(
            folder.name, replay_id, mode, 0, 0, [], [],
            f'orientation mismatch: bot {our_bot_gen} vs true {true_generals.get(player_index)}')

    log_has_underest, log_has_bc_emgnce, log_has_over_elim_reset, has_general_trade = fast_scan_log_flags(folder)

    # Parse all txtmap footers once.
    turn_footers: typing.List[typing.Tuple[int, typing.Dict[str, str]]] = []
    for p in txtmaps:
        f = parse_footer(p)
        t = int(f.get('turn', p.stem) or p.stem)
        turn_footers.append((t, f))

    incidents: typing.List[OverLimitIncident] = []
    near_misses: typing.List[OverLimitIncident] = []
    incident_unelim_context: typing.List[
        typing.Tuple[OverLimitIncident, typing.Dict[typing.Tuple[int, int], int], typing.Dict[typing.Tuple[int, int], int]]
    ] = []

    enemies_checked = 0
    for enemy_idx in enemies:
        true_xy = true_generals.get(enemy_idx)
        if true_xy is None:
            continue
        enemies_checked += 1
        enemy_char = PLAYER_CHAR_BY_INDEX[enemy_idx]
        enemy_team = team_by_player[enemy_idx]
        true_x, true_y = true_xy
        true_tile_idx = true_y * width + true_x

        prev_valid_at_true: bool | None = None
        prev_valid_cnt = 0
        prev_soft_disabled = 0
        prev_unelim: typing.Dict[typing.Tuple[int, int], int] = {}
        prev_footer: typing.Dict[str, str] = {}
        active_invalid_incident: OverLimitIncident | None = None
        last_wrong_pin: str = ''
        enemy_name = first_footer.get(f'{enemy_char}Username', f'p{enemy_idx}')

        for turn, footer in turn_footers:
            if footer.get(f'{enemy_char}Dead', 'False') == 'True':
                break

            valid_str = footer.get(f'{enemy_char}ValidGeneralPos', '')
            if len(valid_str) <= true_tile_idx:
                prev_footer = footer
                continue

            soft_str = footer.get(f'{enemy_char}SoftGenElim', '')
            soft_disabled = int(footer.get(f'{enemy_char}SoftGenElimDisabled', '0') or '0')
            valid_at_true = valid_str[true_tile_idx] == '1'
            soft_at_true = 1 if (len(soft_str) > true_tile_idx and soft_str[true_tile_idx] == '1') else 0
            valid_cnt = valid_str.count('1')
            gen_str = footer.get(f'{enemy_char}General', '')
            gen_known = bool(gen_str)
            cur_unelim = parse_unelim_dict(footer.get(f'{enemy_char}UneliminatedEmergences', ''), width)

            def make_incident(kind: str, wrong_pin: str = '') -> OverLimitIncident:
                return OverLimitIncident(
                    game=folder.name,
                    replay_id=replay_id,
                    mode=mode,
                    enemy_index=enemy_idx,
                    enemy_char=enemy_char,
                    enemy_name=enemy_name,
                    turn=turn,
                    incident_kind=kind,
                    cause='',
                    true_x=true_x,
                    true_y=true_y,
                    prev_valid_cnt=prev_valid_cnt,
                    new_valid_cnt=valid_cnt,
                    soft_at_true=soft_at_true,
                    soft_disabled=soft_disabled,
                    invalid_turns=0,
                    restored_turn=-1,
                    wrong_pin_xy=wrong_pin,
                    underest_by=None,
                    ot_fog_avail=parse_opt_int(footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total'),
                    ot_fog_avail_true=parse_opt_int(footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total_true'),
                    ot_fog_city=parse_opt_int(footer, f'ot_{enemy_team}_stats_approximate_fog_city_army'),
                    ot_prev_fog_avail=parse_opt_int(prev_footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total'),
                    ot_prev_fog_avail_true=parse_opt_int(prev_footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total_true'),
                    ot_prev_fog_city=parse_opt_int(prev_footer, f'ot_{enemy_team}_stats_approximate_fog_city_army'),
                    ot_tcs=footer.get(f'ot_{enemy_char}_tcs', ''),
                    enemy_score=parse_opt_int(footer, f'{enemy_char}Score'),
                    enemy_tiles=parse_opt_int(footer, f'{enemy_char}Tiles'),
                    enemy_cities=parse_opt_int(footer, f'{enemy_char}CityCount'),
                    army_in_fog_orig=None,
                    army_in_fog_adj=None,
                    limit_tile='',
                    limit_dist=None,
                    true_manhattan_from_limit=None,
                    emergence_amt=None,
                    key_log_line='',
                )

            # Wrong general pinned (e.g. _check_over_elimination forced a lone wrong fog tile).
            # Emit only on the turn the wrong pin starts or changes target.
            if gen_known:
                gen_xy = parse_xy(gen_str)
                if gen_xy is not None and gen_xy != true_xy:
                    if gen_str != last_wrong_pin:
                        inc = make_incident('WRONG_PIN', wrong_pin=gen_str)
                        incidents.append(inc)
                        incident_unelim_context.append((inc, dict(prev_unelim), dict(cur_unelim)))
                        last_wrong_pin = gen_str
                else:
                    # True general legitimately discovered; stop tracking invalidation for this player.
                    break
            else:
                last_wrong_pin = ''

            # Detect true general dropping out of ValidGeneralPos
            if not valid_at_true:
                if prev_valid_at_true is None or prev_valid_at_true:
                    kind = 'T1_INVALID' if prev_valid_at_true is None else 'TRUE_GEN_ELIMINATED'
                    inc = make_incident(kind)
                    inc.invalid_turns = 1
                    incidents.append(inc)
                    incident_unelim_context.append((inc, dict(prev_unelim), dict(cur_unelim)))
                    active_invalid_incident = inc
                elif active_invalid_incident is not None:
                    active_invalid_incident.invalid_turns += 1
            else:
                if active_invalid_incident is not None:
                    active_invalid_incident.restored_turn = turn
                    active_invalid_incident = None

            # Detect over-elimination reset even if true general survived or was restored same-turn
            unelim_bumped = any(
                k in cur_unelim and cur_unelim[k] > prev_d
                for k, prev_d in prev_unelim.items()
            )
            reset_happened = (
                prev_valid_at_true is not None
                and (
                    valid_cnt > prev_valid_cnt
                    or (soft_disabled == 1 and prev_soft_disabled == 0)
                    or unelim_bumped
                )
            )
            if reset_happened:
                inc = make_incident('OVER_ELIM_RESET')
                incidents.append(inc)
                incident_unelim_context.append((inc, dict(prev_unelim), dict(cur_unelim)))

            prev_valid_at_true = valid_at_true
            prev_valid_cnt = valid_cnt
            prev_soft_disabled = soft_disabled
            prev_unelim = cur_unelim
            prev_footer = footer

    # Lazily index the game log ONLY when we have incidents or need near-miss extraction.
    needs_log = bool(incidents) or (args.include_near_misses and (log_has_underest or log_has_bc_emgnce or log_has_over_elim_reset))
    if needs_log:
        log_files = sorted(folder.glob('_*.txt'))
        if len(log_files) == 1:
            log_index = GameLogIndex.load(str(log_files[0]))
            for inc, prev_u, cur_u in incident_unelim_context:
                lines = extract_turn_diagnostic_lines(log_index, inc.turn)
                classify_incident_from_lines(inc, lines, prev_u, cur_u)

            if args.include_near_misses and (log_has_underest or log_has_bc_emgnce):
                incident_turns = {(inc.turn, inc.enemy_index) for inc in incidents}
                footer_by_turn = {t: f for t, f in turn_footers}
                for turn in sorted(log_index.turns):
                    lines = extract_turn_diagnostic_lines(log_index, turn)
                    if not any('UNDEREST OppTrack' in l or 'BC emgnce ' in l for l in lines):
                        continue
                    footer = footer_by_turn.get(turn, {})
                    prev_footer = footer_by_turn.get(turn - 1, {})
                    for enemy_idx in enemies:
                        if (turn, enemy_idx) in incident_turns:
                            continue
                        true_xy = true_generals.get(enemy_idx)
                        if true_xy is None:
                            continue
                        enemy_char = PLAYER_CHAR_BY_INDEX[enemy_idx]
                        if footer.get(f'{enemy_char}General', ''):
                            continue
                        enemy_team = team_by_player[enemy_idx]
                        valid_str = footer.get(f'{enemy_char}ValidGeneralPos', '')
                        nm = OverLimitIncident(
                            game=folder.name,
                            replay_id=replay_id,
                            mode=mode,
                            enemy_index=enemy_idx,
                            enemy_char=enemy_char,
                            enemy_name=first_footer.get(f'{enemy_char}Username', f'p{enemy_idx}'),
                            turn=turn,
                            incident_kind='NEAR_MISS_OT_EMGNCE',
                            cause='',
                            true_x=true_xy[0],
                            true_y=true_xy[1],
                            prev_valid_cnt=prev_footer.get(f'{enemy_char}ValidGeneralPos', '').count('1'),
                            new_valid_cnt=valid_str.count('1'),
                            soft_at_true=0,
                            soft_disabled=int(footer.get(f'{enemy_char}SoftGenElimDisabled', '0') or '0'),
                            invalid_turns=0,
                            restored_turn=-1,
                            wrong_pin_xy='',
                            underest_by=None,
                            ot_fog_avail=parse_opt_int(footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total'),
                            ot_fog_avail_true=parse_opt_int(footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total_true'),
                            ot_fog_city=parse_opt_int(footer, f'ot_{enemy_team}_stats_approximate_fog_city_army'),
                            ot_prev_fog_avail=parse_opt_int(prev_footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total'),
                            ot_prev_fog_avail_true=parse_opt_int(prev_footer, f'ot_{enemy_team}_stats_approximate_fog_army_available_total_true'),
                            ot_prev_fog_city=parse_opt_int(prev_footer, f'ot_{enemy_team}_stats_approximate_fog_city_army'),
                            ot_tcs=footer.get(f'ot_{enemy_char}_tcs', ''),
                            enemy_score=parse_opt_int(footer, f'{enemy_char}Score'),
                            enemy_tiles=parse_opt_int(footer, f'{enemy_char}Tiles'),
                            enemy_cities=parse_opt_int(footer, f'{enemy_char}CityCount'),
                            army_in_fog_orig=None,
                            army_in_fog_adj=None,
                            limit_tile='',
                            limit_dist=None,
                            true_manhattan_from_limit=None,
                            emergence_amt=None,
                            key_log_line='',
                        )
                        classify_incident_from_lines(nm, lines, {}, {})
                        near_misses.append(nm)

    return GameScanSummary(
        game=folder.name,
        replay_id=replay_id,
        mode=mode,
        turns_scanned=len(turn_footers),
        enemies_checked=enemies_checked,
        incidents=incidents,
        near_misses=near_misses,
        skip_reason='',
        has_general_trade=has_general_trade,
        unverified_truemap=unverified,
        log_has_underest=log_has_underest,
        log_has_bc_emgnce=log_has_bc_emgnce,
        log_has_over_elim_reset=log_has_over_elim_reset,
    )


def list_target_folders(args: ScanArgs) -> typing.List[Path]:
    """Resolve the list of game folders to scan, newest first."""
    if args.folders:
        return [Path(p) for p in args.folders]
    root = Path(args.scan_root)
    if not root.is_dir():
        return []
    candidates = [p for p in root.iterdir() if p.is_dir() and '---' in p.name]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    if args.game_filter:
        candidates = [p for p in candidates if args.game_filter in p.name]
    kept: typing.List[Path] = []
    for folder in candidates:
        if any(True for _ in folder.glob('*.txtmap')):
            kept.append(folder)
        if len(kept) >= args.max_games:
            break
    return kept


def write_reports(summaries: typing.List[GameScanSummary], out_dir: Path) -> None:
    """Write CSV and human-readable detail reports to `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / 'over_limiting_incidents.csv'
    detail_path = out_dir / 'over_limiting_details.txt'

    all_incidents = [inc for s in summaries for inc in s.incidents]
    all_near = [nm for s in summaries for nm in s.near_misses]

    fields = [
        'game', 'replay_id', 'mode', 'enemy_index', 'enemy_char', 'enemy_name',
        'turn', 'incident_kind', 'cause', 'true_x', 'true_y',
        'prev_valid_cnt', 'new_valid_cnt', 'soft_at_true', 'soft_disabled',
        'invalid_turns', 'restored_turn', 'wrong_pin_xy', 'underest_by',
        'ot_prev_fog_avail', 'ot_prev_fog_avail_true', 'ot_prev_fog_city',
        'ot_fog_avail', 'ot_fog_avail_true', 'ot_fog_city', 'ot_tcs',
        'enemy_score', 'enemy_tiles', 'enemy_cities',
        'army_in_fog_orig', 'army_in_fog_adj',
        'limit_tile', 'limit_dist', 'true_manhattan_from_limit', 'emergence_amt',
        'key_log_line',
    ]

    with open(csv_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(fields)
        for inc in all_incidents + all_near:
            writer.writerow([
                inc.game, inc.replay_id, inc.mode, inc.enemy_index, inc.enemy_char, inc.enemy_name,
                inc.turn, inc.incident_kind, inc.cause, inc.true_x, inc.true_y,
                inc.prev_valid_cnt, inc.new_valid_cnt, inc.soft_at_true, inc.soft_disabled,
                inc.invalid_turns, inc.restored_turn, inc.wrong_pin_xy, inc.underest_by,
                inc.ot_prev_fog_avail, inc.ot_prev_fog_avail_true, inc.ot_prev_fog_city,
                inc.ot_fog_avail, inc.ot_fog_avail_true, inc.ot_fog_city, inc.ot_tcs,
                inc.enemy_score, inc.enemy_tiles, inc.enemy_cities,
                inc.army_in_fog_orig, inc.army_in_fog_adj,
                inc.limit_tile, inc.limit_dist, inc.true_manhattan_from_limit, inc.emergence_amt,
                inc.key_log_line,
            ])

    scanned = [s for s in summaries if not s.skip_reason]
    skipped = [s for s in summaries if s.skip_reason]
    true_gen_killed = [i for i in all_incidents if i.incident_kind in ('TRUE_GEN_ELIMINATED', 'T1_INVALID')]
    wrong_pins = [i for i in all_incidents if i.incident_kind == 'WRONG_PIN']
    resets = [i for i in all_incidents if i.incident_kind == 'OVER_ELIM_RESET']

    lines: typing.List[str] = []
    lines.append('=== OVER-LIMITING SCAN SUMMARY ===')
    lines.append(f'Games requested: {len(summaries)} | scanned: {len(scanned)} | skipped: {len(skipped)}')
    lines.append(
        f'True general eliminated/invalid incidents: {len(true_gen_killed)} '
        f'(across {len({i.game for i in true_gen_killed})} games)')
    lines.append(
        f'Over-elimination resets: {len(resets)} '
        f'(across {len({i.game for i in resets})} games)')
    lines.append(
        f'Wrong-general pins: {len(wrong_pins)} '
        f'(across {len({i.game for i in wrong_pins})} games)')
    lines.append(
        f'Games with log UNDEREST OppTrack: {sum(1 for s in scanned if s.log_has_underest)} | '
        f'BC emgnce: {sum(1 for s in scanned if s.log_has_bc_emgnce)} | '
        f'over-elim reset log: {sum(1 for s in scanned if s.log_has_over_elim_reset)}')
    lines.append('')

    lines.append('=== TRUE-GENERAL-ELIMINATED BY CAUSE ===')
    cause_counts = Counter(i.cause for i in true_gen_killed)
    for cause, cnt in cause_counts.most_common():
        games_cnt = len({i.game for i in true_gen_killed if i.cause == cause})
        lines.append(f'  {cause:<38s} incidents={cnt:3d}  games={games_cnt:3d}')
    lines.append('')

    lines.append('=== INCIDENT TABLE ===')
    for inc in all_incidents:
        lines.append(
            f'  {inc.game}  p{inc.enemy_index}({inc.enemy_char}:{inc.enemy_name})  '
            f't{inc.turn:4d}  {inc.incident_kind:<20s}  cause={inc.cause:<34s}  '
            f'true=({inc.true_x},{inc.true_y})  valid:{inc.prev_valid_cnt}->{inc.new_valid_cnt}  '
            f'invTurns={inc.invalid_turns}  restored={inc.restored_turn}  '
            f'lim={inc.limit_tile}@{inc.limit_dist}(manh={inc.true_manhattan_from_limit})  '
            f'underest={inc.underest_by}  '
            f'prevOT=(av={inc.ot_prev_fog_avail},tr={inc.ot_prev_fog_avail_true},city={inc.ot_prev_fog_city})  '
            f'fogAdj={inc.army_in_fog_orig}->{inc.army_in_fog_adj}')
        if inc.key_log_line:
            lines.append(f'      key: {inc.key_log_line}')

    if all_near:
        lines.append('')
        lines.append('=== NEAR MISSES (UNDEREST / BC emgnce where true general survived) ===')
        for nm in all_near:
            lines.append(
                f'  {nm.game}  p{nm.enemy_index}  t{nm.turn:4d}  cause={nm.cause:<32s}  '
                f'true=({nm.true_x},{nm.true_y})  lim={nm.limit_tile}@{nm.limit_dist}(manh={nm.true_manhattan_from_limit})  '
                f'underest={nm.underest_by}  '
                f'prevOT=(av={nm.ot_prev_fog_avail},tr={nm.ot_prev_fog_avail_true},city={nm.ot_prev_fog_city})')
            if nm.key_log_line:
                lines.append(f'      key: {nm.key_log_line}')

    lines.append('')
    lines.append('=== DETAILED MATCHED LOG LINES PER INCIDENT ===')
    for inc in all_incidents:
        lines.append(
            f'--- {inc.game} p{inc.enemy_index}({inc.enemy_char}) t{inc.turn} '
            f'{inc.incident_kind} [{inc.cause}] true=({inc.true_x},{inc.true_y}) '
            f'valid {inc.prev_valid_cnt}->{inc.new_valid_cnt} ---')
        for ml in inc.matched_lines[:40]:
            lines.append(f'  {ml}')

    if skipped:
        lines.append('')
        lines.append('=== SKIPPED GAMES ===')
        for s in skipped:
            lines.append(f'  {s.game}: {s.skip_reason}')

    report_text = '\n'.join(lines) + '\n'
    detail_path.write_text(report_text, encoding='utf-8')
    LOGGER.info(f'Wrote {csv_path}')
    LOGGER.info(f'Wrote {detail_path}')
    # Also log the summary header + incident table directly to stdout.
    summary_end = report_text.find('=== DETAILED MATCHED LOG LINES')
    LOGGER.info('\n' + (report_text[:summary_end] if summary_end > 0 else report_text))


def parse_args(argv: typing.Sequence[str] | None) -> ScanArgs:
    """Parse CLI arguments."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        '--scan-root',
        default='',
        help='grouped game logs root (default: grouped_folder from run_config.txt)')
    p.add_argument(
        '--folder',
        action='append',
        default=[],
        help='explicit game folder(s) to scan instead of listing --scan-root (repeatable)')
    p.add_argument(
        '--out',
        default=str(DEFAULT_OUTPUT_ROOT),
        help='output directory for CSV and detailed report')
    p.add_argument(
        '--max-games',
        type=int,
        default=50,
        help='max recent games to scan from --scan-root')
    p.add_argument(
        '--game-filter',
        default='',
        help='substring filter on folder names')
    p.add_argument(
        '--modes',
        default='1v1,2v2,ffa',
        help='comma-separated game modes to include (empty for all)')
    p.add_argument(
        '--generals-events-repo',
        default='',
        help='path to generals-events repo (default: run_config.txt)')
    p.add_argument(
        '--include-near-misses',
        action='store_true',
        help='also record UNDEREST OppTrack / BC emgnce turns where true general survived')
    ns = p.parse_args(argv)
    modes = {m.strip().lower() for m in ns.modes.split(',') if m.strip()}
    return ScanArgs(
        scan_root=ns.scan_root,
        folders=ns.folder,
        out=ns.out,
        max_games=ns.max_games,
        game_filter=ns.game_filter,
        modes=modes,
        generals_events_repo=ns.generals_events_repo,
        include_near_misses=ns.include_near_misses,
    )


def main(argv: typing.Sequence[str] | None = None) -> int:
    """Entrypoint for scanning recent live games for enemy-general over-limiting."""
    args = parse_args(argv)
    logbook.StreamHandler(
        sys.stdout,
        level=logbook.INFO,
        filter=lambda record, _h: record.channel == LOG_CHANNEL,
        bubble=True,
    ).push_application()

    cfg = read_run_config()
    if not args.scan_root:
        args.scan_root = cfg.get('grouped_folder', r'C:\GeneralsLogs\GroupedLogs')
    generals_events_repo = args.generals_events_repo or cfg.get('generals_events_repo', '')

    folders = list_target_folders(args)
    LOGGER.info(f'Scanning {len(folders)} game folder(s)...')

    summaries: typing.List[GameScanSummary] = []
    for idx, folder in enumerate(folders, start=1):
        summary = scan_game_folder(folder, args, generals_events_repo)
        summaries.append(summary)
        status = summary.skip_reason if summary.skip_reason else (
            f'turns={summary.turns_scanned} enemies={summary.enemies_checked} '
            f'incidents={len(summary.incidents)} near={len(summary.near_misses)}'
            f'{" [UNDEREST]" if summary.log_has_underest else ""}'
            f'{" [BC_EMG]" if summary.log_has_bc_emgnce else ""}'
            f'{" [RESET_LOG]" if summary.log_has_over_elim_reset else ""}')
        LOGGER.info(f'[{idx:2d}/{len(folders)}] {folder.name}: {status}')

    write_reports(summaries, Path(args.out))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
