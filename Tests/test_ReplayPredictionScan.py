import os
import unittest
from collections import defaultdict
from pathlib import Path

os.environ.setdefault('bypass_ui', 'True')

from LiveGameAnalysis.ScanReplaysForGeneralPrediction import (
    export_replay, run_perspective)

FIXTURES = (
    Path(__file__).resolve().parents[1]
    / 'LiveGameAnalysis' / 'ReplayFixtures')


class ReplayPredictionScanTests(unittest.TestCase):
    """Replay-scan checks on committed export fixtures — fully offline.

    ``export_replay`` resolves start.txtmap/moves.json from the fixture
    directory without hitting the server, and ``run_perspective`` sims the
    recorded game through a real bot's ArmyTracker pipeline.

    The 1v1 fixture doubles as a survival regression for the corpus-derived
    hard-elimination thresholds: every emitted turn must keep the true
    enemy general above the rule floors (see
    AnalyzeGeneralPredictionElimination.py — 0 kills / 36,748 turns on the
    300-game corpus).
    """

    def test_1v1_fixture_emits_metrics_and_survives_elimination_rules(self):
        export = export_replay(
            'aDGJc7F9T', FIXTURES / 'aDGJc7F9T', 'na', 0)
        self.assertEqual(export.mode, '1v1')
        self.assertEqual(len(export.generals), 2)

        # min_emergences=3 matches the expanded corpus gate and keeps this
        # fixture robust: p0's emergence-source count sits near the old
        # 6-source boundary (~4-9 total) and fog-guess nondeterminism could
        # otherwise drop an entire run below the gate.
        results = run_perspective(
            export, 0, strict=True, max_turns=350, min_emergences=3)
        self.assertEqual(len(results), 1)
        game = results[0]
        self.assertEqual(game.enemy_index, 1)
        self.assertEqual(game.error_turns, 0)
        self.assertGreater(len(game.rows), 0)

        metrics_by_turn: dict[int, dict[str, tuple[float, float]]] = (
            defaultdict(dict))
        for row in game.rows:
            if row.true_val is not None and row.max_val is not None:
                metrics_by_turn[row.turn][row.metric] = (
                    row.true_val, row.max_val)
        turns = sorted(metrics_by_turn)
        self.assertGreater(len(turns), 10)

        emitted = set(metrics_by_turn[turns[-1]])
        # The corpus-derived pick + fairness metrics must emit on this
        # fixture (spawn fairness is active in 1v1). 'predicted' is not
        # required — init-only sims never set targetPlayer, so the committed
        # pick metric legitimately stays absent on these runs.
        for required in (
                'tFairEd85*tGate20', 'fairEd', 'fair3', 'edBonus',
                'emgLocality', 'pathConsistency', 'composite'):
            self.assertIn(required, emitted)

        # Hard-elimination survival regression: on every evaluated turn the
        # true general must stay above the rule floors. These are the
        # zero-kill thresholds measured on the 300-game corpus —
        # fairEd<0.35*max, edBonus<0.40*max, fair3<0.50 absolute —
        # plus the union the candidate production rule composes.
        ELIM_CLAUSES = (
            ('fairEd', 0.35), ('edBonus', 0.40), ('fair3', 0.50))
        for turn in turns:
            vals = metrics_by_turn[turn]
            for metric, thr in ELIM_CLAUSES:
                if metric not in vals:
                    continue
                true_val, max_val = vals[metric]
                if metric == 'fair3':
                    self.assertGreaterEqual(
                        true_val, thr,
                        f't{turn}: {metric} true {true_val} under abs {thr}')
                elif max_val > 0:
                    self.assertGreaterEqual(
                        true_val, thr * max_val,
                        f't{turn}: {metric} true {true_val} under '
                        f'{thr}*max {thr * max_val}')

    def test_ffa_fixture_evaluates_per_enemy(self):
        export = export_replay(
            'm_3VvG4kR', FIXTURES / 'm_3VvG4kR', 'na', 0)
        self.assertEqual(export.mode, 'classic')
        self.assertEqual(len(export.generals), 8)

        results = run_perspective(
            export, 1, strict=True,
            min_emergences=3, min_valid=10, max_turns=600)
        self.assertEqual(len(results), 7)
        # One GameResult per non-teammate enemy, name-suffixed.
        enemy_indexes = sorted(r.enemy_index for r in results)
        self.assertEqual(enemy_indexes, [0, 2, 3, 4, 5, 6, 7])
        for r in results:
            self.assertTrue(r.game.endswith(f'v{r.enemy_index}'))
            self.assertEqual(r.error_turns, 0)

        evaluated = [r for r in results if r.rows]
        self.assertGreaterEqual(len(evaluated), 1)
        for r in evaluated:
            for row in r.rows:
                # fairness is inactive in FFA — no fair* metric rows.
                self.assertFalse(row.metric.startswith('fair'))
