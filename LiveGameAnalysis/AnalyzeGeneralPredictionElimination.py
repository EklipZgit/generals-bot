#!/usr/bin/env python3.14
"""Offline elimination-rule analysis for general-prediction replay scans.

Three subcommands over the CSVs produced by
``ScanReplaysForGeneralPrediction.py``:

  ``survival <metrics.csv>``
      Per-metric lower-tail quantiles of ``true_val / max_val`` plus a
      violation grid: for each metric M and relative threshold T, the share
      of evaluated turns (and of games) where the true enemy general scored
      below ``T * turn_max`` — i.e. the share a ``M[tile] < T*max`` hard
      eliminator would have discarded.

  ``tiles <tiles.csv>``
      Elimination power per candidate rule against the per-tile dump
      (``--tile-dump``): mean/p10/max fraction of candidates removed per
      turn, surviving-candidate counts, and truth-survival at both the turn
      and game level.

  ``rules``
      Print the current recommended production candidate rules.

Statistical caution: evaluated turns within one game are strongly
correlated — per-GAME kill rates are the honest unit for confidence claims.
A rule with zero observed failures over N games supports at most
``1 - 3/N`` (95% confidence, rule of three); ~3000 independent games are
needed to demonstrate 99.9%.

Rules here are *hard eliminators* — they remove tiles from the valid
candidate set consumed by hunting/searching/all-in/racing logic — not
argmax weighting factors. A metric can be a great ranker and a terrible
eliminator (see ``pathConsistency``/``connected*`` below), or vice versa.
"""
import argparse
import csv
import math
import os
import sys
import typing
from collections import defaultdict

os.environ.setdefault('bypass_ui', 'True')

REPOSITORY_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPOSITORY_ROOT not in sys.path:
    sys.path.insert(0, REPOSITORY_ROOT)

import logbook

LOGGER = logbook.Logger('gp-elim')

# Per-tile base fields emitted by --tile-dump (must match the runner's
# TILE_DUMP_FIELDS). Older dumps may carry additional retired columns —
# clause fields are looked up by name, so extras are simply ignored.
TILE_DUMP_FIELDS = [
    'composite', 'ed', 'edUngated', 'emgLocality', 'edBonus',
    'pathConsistency', 'fair3', 'fairEd', 'connectedDist', 'connected',
]
SUM_FIELDS = ['nEmg+edB', 'nEmg+edB+gate', 'nEmg+fairEd+gate']

# Metrics worth considering as elimination clauses (products/masks whose
# truth is already at zero most turns can never be eliminators — excluded).
SURVIVAL_SHORTLIST = {
    'fair2', 'fair3', 'fair4', 'fairEd', 'fairEd2', 'fairEd4',
    'edBonus', 'edUngated', 'emgLocality', 'ed', 'composite',
    'pathConsistency', 'connectedDist', 'connected', 'connectedSpread',
    'nEmg+edB', 'nEmg+edB+gate', 'nEmg+fairEd+gate', 'nConnD+fairEd+gate',
}

# ---------------------------------------------------------------------------
# candidate elimination rules
# ---------------------------------------------------------------------------
# A rule = list of (field, kind, threshold) clauses; a tile is ELIMINATED
# when ANY clause fails (score < threshold). kind: 'rel' = fraction of the
# turn's candidate max, 'abs' = absolute raw-score floor. A rule only applies
# on turns where every clause field has a positive turn max — a zeroed
# matrix marks an unavailable metric, which must never eliminate.
#
# Naming in the tables below: 'fEd' = fairEd, 'edB' = edBonus,
# 'f3' = fair3, 'nEg' = nEmg+edB+gate, 'connD' = connectedDist.

RuleClauses = typing.List[typing.Tuple[str, str, float]]

CANDIDATE_RULES: typing.List[typing.Tuple[str, RuleClauses]] = [
    # --- singles: relative thresholds ---
    ('edB<0.10', [('edBonus', 'rel', 0.10)]),
    ('edB<0.20', [('edBonus', 'rel', 0.20)]),
    ('edB<0.30', [('edBonus', 'rel', 0.30)]),
    ('edB<0.35', [('edBonus', 'rel', 0.35)]),
    ('edB<0.40', [('edBonus', 'rel', 0.40)]),
    ('edB<0.45', [('edBonus', 'rel', 0.45)]),
    ('fairEd<0.30', [('fairEd', 'rel', 0.30)]),
    ('fairEd<0.35', [('fairEd', 'rel', 0.35)]),
    ('fairEd<0.37', [('fairEd', 'rel', 0.37)]),
    ('fairEd2<0.40', [('fairEd2', 'rel', 0.40)]),
    ('fair3<0.50rel', [('fair3', 'rel', 0.50)]),
    ('nEmgEdBg<0.40', [('nEmg+edB+gate', 'rel', 0.40)]),
    ('nEmgEdBg<0.45', [('nEmg+edB+gate', 'rel', 0.45)]),
    ('nEmgFairEdg<0.45', [('nEmg+fairEd+gate', 'rel', 0.45)]),
    ('ed<0.08', [('ed', 'rel', 0.08)]),
    ('emgLoc<0.15', [('emgLocality', 'rel', 0.15)]),
    ('emgLoc<0.20', [('emgLocality', 'rel', 0.20)]),
    ('edUngated<0.15', [('edUngated', 'rel', 0.15)]),
    ('edUngated<0.25', [('edUngated', 'rel', 0.25)]),
    ('connD<1', [('connectedDist', 'rel', 0.17)]),
    ('connD<2', [('connectedDist', 'rel', 0.34)]),
    ('composite<0.08', [('composite', 'rel', 0.08)]),
    ('composite<0.12', [('composite', 'rel', 0.12)]),
    # --- singles: absolute thresholds (spawn-fairness weight powers) ---
    ('fair3<0.50abs', [('fair3', 'abs', 0.50)]),
    ('fair3<0.45abs', [('fair3', 'abs', 0.45)]),
    ('fair3<0.40abs', [('fair3', 'abs', 0.40)]),
    ('fair2<0.60abs', [('fair2', 'abs', 0.60)]),
    # --- unions (tile cut iff ANY clause fails) ---
    ('fEd.35|edB.45',
     [('fairEd', 'rel', 0.35), ('edBonus', 'rel', 0.45)]),
    ('fEd.37|edB.45',
     [('fairEd', 'rel', 0.37), ('edBonus', 'rel', 0.45)]),
    ('fEd.35|edB.45|f3.50',
     [('fairEd', 'rel', 0.35), ('edBonus', 'rel', 0.45),
      ('fair3', 'rel', 0.50)]),
    ('fEd.37|edB.45|f3.50',
     [('fairEd', 'rel', 0.37), ('edBonus', 'rel', 0.45),
      ('fair3', 'rel', 0.50)]),
    ('fEd.35|edB.45|nEg.45',
     [('fairEd', 'rel', 0.35), ('edBonus', 'rel', 0.45),
      ('nEmg+edB+gate', 'rel', 0.45)]),
    ('edB.45|f3.50',
     [('edBonus', 'rel', 0.45), ('fair3', 'rel', 0.50)]),
    ('fEd.30|edB.42',
     [('fairEd', 'rel', 0.30), ('edBonus', 'rel', 0.42)]),
    ('f3.50abs|edB.45',
     [('fair3', 'abs', 0.50), ('edBonus', 'rel', 0.45)]),
    ('edB.20|gate.20',
     [('edBonus', 'rel', 0.20), ('pathConsistency', 'rel', 0.20)]),
    # --- margin-safe deployable unions (all clauses at held-out-validated
    # boundaries — the production candidates) ---
    ('fEd.35|edB.40|f3.45abs',
     [('fairEd', 'rel', 0.35), ('edBonus', 'rel', 0.40),
      ('fair3', 'abs', 0.45)]),
    ('fEd.35|f3.45abs',
     [('fairEd', 'rel', 0.35), ('fair3', 'abs', 0.45)]),
    ('f3.45abs|edB.40',
     [('fair3', 'abs', 0.45), ('edBonus', 'rel', 0.40)]),
    # --- FFA-safe emergence-locality unions (zero kills on the FFA corpus;
    # fairness clauses are ineligible there — matrices stay zero) ---
    ('emgLoc<0.10', [('emgLocality', 'rel', 0.10)]),
    ('edUngated<0.12', [('edUngated', 'rel', 0.12)]),
    ('ed<0.05', [('ed', 'rel', 0.05)]),
    ('emgLoc.10|edUng.15',
     [('emgLocality', 'rel', 0.10), ('edUngated', 'rel', 0.15)]),
    ('ed.05|edUng.15',
     [('ed', 'rel', 0.05), ('edUngated', 'rel', 0.15)]),
    ('emgLoc.05|edUng.12|ed.05',
     [('emgLocality', 'rel', 0.05), ('edUngated', 'rel', 0.12),
      ('ed', 'rel', 0.05)]),
]


def _clause_fails(
        tile_vals: typing.Dict[str, float | None],
        maxes: typing.Dict[str, float],
        clauses: RuleClauses) -> bool:
    """True when any clause eliminates this tile. ``None`` = metric
    unavailable for the tile -> never eliminates."""
    for fld, kind, thr in clauses:
        v = tile_vals.get(fld)
        if v is None:
            continue
        if kind == 'abs':
            if v < thr:
                return True
        else:
            mx = maxes.get(fld, 0.0)
            if mx > 0 and v < thr * mx:
                return True
    return False


def _rule_usable(
        maxes: typing.Dict[str, float], clauses: RuleClauses) -> bool:
    """A rule applies only when every clause metric has a positive turn max
    (zeroed/unavailable matrices must never eliminate)."""
    return all(maxes.get(fld, 0.0) > 0 for fld, _k, _th in clauses)


# ---------------------------------------------------------------------------
# survival — metrics.csv analysis
# ---------------------------------------------------------------------------


def cmd_survival(metrics_csv: str, out_path: str | None) -> int:
    """Lower-tail quantiles + relative-threshold violation grid per metric.

    For each shortlisted metric: distribution of true_val/max_val across all
    evaluated turns, then for each grid threshold the fraction of turns and
    of games where truth falls below it (what that eliminator would kill).
    """
    # game -> turn -> {metric: (true_val, max_val)}
    data: typing.Dict[str, typing.Dict[int, typing.Dict[str, typing.Tuple[float, float]]]] = (
        defaultdict(lambda: defaultdict(dict)))
    n_rows = 0
    with open(metrics_csv, newline='') as f:
        for row in csv.DictReader(f):
            m = row['metric']
            if m not in SURVIVAL_SHORTLIST or row['error'] or \
                    row['unverified'] == '1':
                continue
            if not row['max_val'] or not row['true_val']:
                continue
            mx = float(row['max_val'])
            data[row['game']][int(row['turn'])][m] = (
                float(row['true_val']), mx)
            n_rows += 1
            if n_rows % 2_000_000 == 0:
                LOGGER.info(f'survival: {n_rows / 1e6:.0f}M rows')

    games = sorted(data)
    turns = [(g, t) for g in games for t in data[g]]
    LOGGER.info(f'survival: {len(games)} games, {len(turns)} turns, '
                 f'{n_rows} metric rows')

    lines: typing.List[str] = []
    lines.append('=== observed truth minima (per metric) ===')
    for m in sorted(SURVIVAL_SHORTLIST):
        abs_min = math.inf
        rel_min = math.inf
        cnt = 0
        for g, t in turns:
            if m in data[g][t]:
                tv, mx = data[g][t][m]
                abs_min = min(abs_min, tv)
                if mx > 0:
                    rel_min = min(rel_min, tv / mx)
                cnt += 1
        if cnt:
            lines.append(
                f'{m:22s} n={cnt:6d} abs_min={abs_min:12.4f} '
                f'rel_min={rel_min:8.4f}')

    grid = [0.05, 0.08, 0.10, 0.12, 0.15, 0.20, 0.25, 0.30, 0.35,
            0.40, 0.45, 0.50]
    lines.append('')
    lines.append('=== single-metric eliminations (truth below T*max), '
                 'turn% | game% ===')
    lines.append(f'{"metric":22s} ' + ' '.join(f'{g:>13.2f}' for g in grid))
    for m in sorted(SURVIVAL_SHORTLIST):
        cells = []
        for thr in grid:
            tk = tt = 0
            kg = set()
            for g, t in turns:
                d = data[g][t]
                if m not in d or d[m][1] <= 0:
                    continue
                tt += 1
                if d[m][0] < thr * d[m][1]:
                    tk += 1
                    kg.add(g)
            cells.append(f'{100 * tk / max(1, tt):5.2f}|{100 * len(kg) / max(1, len(games)):4.1f}')
        lines.append(f'{m:22s} ' + ' '.join(f'{c:>13s}' for c in cells))

    # union combos over metrics.csv (truth-only, no tile detail)
    lines.append('')
    lines.append('=== union-rule eliminations (truth fails ANY clause) ===')
    for name, clauses in CANDIDATE_RULES:
        if any(kind == 'abs' for _f, kind, _t in clauses):
            continue  # absolute clauses need per-tile scale; tiles CSV only
        tk = tt = 0
        kg = set()
        for g, t in turns:
            d = data[g][t]
            ok = True
            for fld, _k, _th in clauses:
                if fld not in d or d[fld][1] <= 0:
                    ok = False
                    break
            if not ok:
                continue
            tt += 1
            if any(d[f][0] < th * d[f][1] for f, _k, th in clauses):
                tk += 1
                kg.add(g)
        lines.append(
            f'{name:30s} turns {tk:4d}/{tt} '
            f'({100 * tk / max(1, tt):6.3f}%)  games {len(kg)}/{len(games)}')

    report = '\n'.join(lines)
    if out_path:
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(report + '\n')
        LOGGER.info(f'wrote {out_path}')
    else:
        LOGGER.info('\n' + report)
    return 0


# ---------------------------------------------------------------------------
# tiles — per-tile elimination power
# ---------------------------------------------------------------------------


def cmd_tiles(tiles_csv: str, out_path: str | None) -> int:
    """Elimination power + truth survival per candidate rule."""
    # (replay, perspective, enemy, turn) -> candidate tile records
    turns: typing.Dict[typing.Tuple[str, int, int, int],
                       typing.List[typing.Dict[str, typing.Any]]] = (
        defaultdict(list))
    with open(tiles_csv, newline='') as f:
        for row in csv.DictReader(f):
            key = (row['replay_id'], int(row['perspective']),
                   int(row['enemy']), int(row['turn']))
            rec: typing.Dict[str, typing.Any] = {
                'is_truth': row['is_truth'] == '1'}
            for fld in TILE_DUMP_FIELDS:
                v = row.get(fld, '')
                rec[fld] = float(v) if v not in ('', None) else None
            turns[key].append(rec)
    n_tiles = sum(len(v) for v in turns.values())
    LOGGER.info(f'tiles: {len(turns)} evaluated turns, {n_tiles} '
                 f'candidate tiles')

    # Reconstruct normalized-sum fields + per-turn maxes (incl. sum fields).
    for tiles in turns.values():
        maxes: typing.Dict[str, float] = {}
        for fld in TILE_DUMP_FIELDS:
            vals = [t[fld] for t in tiles if t[fld] is not None]
            maxes[fld] = max(vals) if vals else 0.0
        for t in tiles:
            def n(f: str, _t=t) -> float | None:
                v = _t[f]
                mx = maxes[f]
                return (v / mx) if (v is not None and mx > 0) else None
            e, b, g = n('emgLocality'), n('edBonus'), n('pathConsistency')
            t['nEmg+edB'] = (
                e + b) if (e is not None and b is not None) else None
            t['nEmg+edB+gate'] = (e + b + g) if (
                e is not None and b is not None and g is not None) else None
            fe = n('fairEd')
            t['nEmg+fairEd+gate'] = (e + fe + g) if (
                e is not None and fe is not None and g is not None) else None
        for sf in SUM_FIELDS:
            vals = [t[sf] for t in tiles if t[sf] is not None]
            maxes[sf] = max(vals) if vals else 0.0
        for t in tiles:
            t['_max'] = maxes

    lines: typing.List[str] = []
    lines.append(
        f'{"rule":26s} {"turns":>6s} {"elimMean":>8s} {"elimP10":>7s} '
        f'{"elimMax":>7s} {"leftAvg":>7s} {"noElim%":>8s} {"kill":>5s} '
        f'{"killGames":>10s}')
    for name, clauses in CANDIDATE_RULES:
        fracs: typing.List[float] = []
        lefts: typing.List[int] = []
        noelim = 0
        tkills = 0
        killed_games: typing.Set[typing.Tuple[str, int, int]] = set()
        for (rid, p, e, _t), tiles in turns.items():
            if not _rule_usable(tiles[0]['_max'], clauses):
                continue
            elim = 0
            truth_cut = False
            for tile in tiles:
                if _clause_fails(tile, tile['_max'], clauses):
                    if tile['is_truth']:
                        truth_cut = True
                    else:
                        elim += 1
            fracs.append(elim / len(tiles))
            lefts.append(len(tiles) - elim)
            if elim == 0:
                noelim += 1
            if truth_cut:
                tkills += 1
                killed_games.add((rid, p, e))
        if not fracs:
            lines.append(f'{name:26s} no eligible turns')
            continue
        fracs_s = sorted(fracs)
        p10 = fracs_s[int(0.1 * (len(fracs_s) - 1))]
        lines.append(
            f'{name:26s} {len(fracs):6d} '
            f'{100 * sum(fracs) / len(fracs):8.2f} {100 * p10:7.2f} '
            f'{100 * max(fracs):7.2f} {sum(lefts) / len(lefts):7.2f} '
            f'{100 * noelim / len(fracs):8.2f} {tkills:5d} '
            f'{len(killed_games):10d}')

    report = '\n'.join(lines)
    if out_path:
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write(report + '\n')
        LOGGER.info(f'wrote {out_path}')
    else:
        LOGGER.info('\n' + report)
    return 0


# ---------------------------------------------------------------------------
# rules — current recommendation
# ---------------------------------------------------------------------------


def cmd_rules() -> int:
    LOGGER.info(
        '\n'
        '=== recommended hard-elimination rules ===\n'
        '1v1 (spawn_fairness_active): tile is ELIMINATED when ANY clause fails\n'
        '  fair3 < 0.45 absolute   — weight^3 floor; truth min 0.523, phase-\n'
        '                           independent (static spawn quality), 0 kills\n'
        '                           at EVERY emergence-source count\n'
        '  edBonus < 0.40*max      — only at emg_sources >= 8: truth dips below\n'
        '                           floor at src 3-7 (149@3, 2@4, 13@5, 142@6,\n'
        '                           28@7 kills on the emg3 corpus); 0 kills on\n'
        '                           all 20,932 turns at src >= 8, any threshold\n'
        '  fairEd < 0.35*max       — only at emg_sources >= 8 (clean at 7 too;\n'
        '                           the shared >=8 gate keeps one boundary)\n'
        '  The old ">=6 sources" evidence gate was thin coverage, not a real\n'
        '  boundary: lowering the scan gate to min_emergences=3 surfaced truth\n'
        '  kills at src 3-7 that the emg6 corpus never sampled.\n'
        '  Deploy shape: fair3 clause applies turn 0 onward (~43% elimination\n'
        '  alone); emergence clauses join at src >= 8 (+~1pp marginal).\n'
        '  Corpus: 325 game-perspective-enemy evals / ~59k turns at emg3\n'
        '  (6/8 shards), superseding the 219-eval emg6 result.\n'
        '\n'
        '  Combined-AND bands add NOTHING: all 252 fair3-AND-fairEd-AND-edB\n'
        '  threshold triples are zero-kill, but the all-three-below region is\n'
        '  ~entirely inside the union set (marginal gain ~0.03%). The union\n'
        '  thresholds are already at the cliff: fEd<0.40|edB<0.50|f3<0.55\n'
        '  kills truth in 4 games (570 turns); do not loosen.\n'
        '\n'
        '  Fairness semantics: inactive fairness (FFA, or 1v1 option-0) is a\n'
        '  neutral 1.0 multiplier — fair3=1.0, fairEd=edB — never 0.0, and\n'
        '  no fairness clause may fire when spawn_fairness_active is False.\n'
        '\n'
        'FFA: NO deployable eliminator — every emergence-distance clause\n'
        'kills truth on the FFA corpus (edB ~36% of turns, connD ~50%,\n'
        'edUngated/emgLoc tails thin to ~0.08 rel min, ed<0.05 kills 0.1%\n'
        'of turns). Fairness fields are inactive in FFA. Keep full\n'
        'valid_general_positions_by_player for FFA consumers.\n'
        '\n'
        '  NOT eliminators: pathConsistency (floor-bound), connected*,\n'
        '  connectedSpread, connGate, coreBase, all t* masks.\n')
    return 0


def main(argv: typing.Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('survival', help='metrics.csv lower-tail analysis')
    p.add_argument('metrics_csv')
    p.add_argument('--out', default='')
    p = sub.add_parser('tiles', help='tiles.csv elimination power')
    p.add_argument('tiles_csv')
    p.add_argument('--out', default='')
    sub.add_parser('rules', help='print recommended rules')
    ns = parser.parse_args(argv)

    logbook.StreamHandler(
        sys.stdout, level=logbook.INFO,
        filter=lambda record, _h: record.channel == 'gp-elim',
        bubble=True).push_application()
    
    if ns.cmd == 'survival':
        return cmd_survival(ns.metrics_csv, ns.out or None)
    if ns.cmd == 'tiles':
        return cmd_tiles(ns.tiles_csv, ns.out or None)
    return cmd_rules()


if __name__ == '__main__':
    sys.exit(main())

