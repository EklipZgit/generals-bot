import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from RunUnittestBaseline import (
    SubTestCountingTextTestResult,
    compute_baseline_accounting,
)


SMOKE_OUTPUT_ROOT = Path(r'C:\cascade-debug-output\generals-bot\test_run_unittest_baseline_smoke')


def _run_suite(suite: unittest.TestSuite) -> SubTestCountingTextTestResult:
    """Run a small in-memory suite through the subtest-counting result implementation."""
    runner = unittest.TextTestRunner(
        stream=io.StringIO(),
        verbosity=2,
        resultclass=SubTestCountingTextTestResult,
    )
    result = runner.run(suite)
    if not isinstance(result, SubTestCountingTextTestResult):
        raise AssertionError('runner returned the wrong result type')
    return result


class RunUnittestBaselineTests(unittest.TestCase):
    """Fast unit coverage for subtest-aware baseline node accounting."""

    def test_subtest_result_records_method_and_subtest_nodes(self) -> None:
        """Verify parent and iteration statuses across pass, fail, error, skip, and duplicate cases."""

        class ComprehensiveFixture(unittest.TestCase):
            """Intentionally failing fixture used only as input to the accounting result."""

            def test_plain_pass(self) -> None:
                """Pass without using subtests."""

            def test_plain_fail(self) -> None:
                """Fail without using subtests."""
                self.fail('intentional plain failure')

            def test_plain_error(self) -> None:
                """Raise an ordinary error without using subtests."""
                raise ValueError('intentional plain error')

            def test_plain_skip(self) -> None:
                """Skip dynamically without using subtests."""
                self.skipTest('intentional plain skip')

            @unittest.skip('intentional decorated skip')
            def test_decorated_skip(self) -> None:
                """Remain unexecuted because of the skip decorator."""

            def test_subtests_all_pass(self) -> None:
                """Pass all three subtest iterations."""
                for case in (1, 2, 3):
                    with self.subTest(case=case):
                        self.assertGreater(case, 0)

            def test_subtests_one_fail(self) -> None:
                """Pass two subtests and fail one subtest."""
                for case in (1, 2, 3):
                    with self.subTest(case=case):
                        if case == 2:
                            self.fail('intentional subtest failure')

            def test_subtests_pass_fail_error(self) -> None:
                """Pass one subtest, fail one, and error one."""
                for case in (1, 2, 3):
                    with self.subTest(case=case):
                        if case == 2:
                            self.fail('intentional subtest failure')
                        if case == 3:
                            raise ValueError('intentional subtest error')

            def test_subtests_skip_middle(self) -> None:
                """Pass two subtests and skip the middle subtest."""
                for case in (1, 2, 3):
                    with self.subTest(case=case):
                        if case == 2:
                            self.skipTest('intentional subtest skip')

            def test_subtests_skip_and_fail(self) -> None:
                """Pass one subtest, skip one, and fail one."""
                for case in (1, 2, 3):
                    with self.subTest(case=case):
                        if case == 2:
                            self.skipTest('intentional subtest skip')
                        if case == 3:
                            self.fail('intentional subtest failure')

            def test_outer_failure_after_passing_subtests(self) -> None:
                """Pass two subtests and then fail in the outer method body."""
                for case in (1, 2):
                    with self.subTest(case=case):
                        self.assertGreater(case, 0)
                self.fail('intentional outer failure')

            def test_duplicate_subtest_descriptions(self) -> None:
                """Use the same subtest description twice to exercise stable disambiguation."""
                for case in (1, 2):
                    with self.subTest(engine='same'):
                        self.assertGreater(case, 0)

        suite = unittest.defaultTestLoader.loadTestsFromTestCase(ComprehensiveFixture)
        result = _run_suite(suite)
        accounting = compute_baseline_accounting(result.recorded_nodes)

        self.assertEqual(12, accounting.methods.total)
        self.assertEqual(4, accounting.methods.passed)
        self.assertEqual(4, accounting.methods.failed)
        self.assertEqual(2, accounting.methods.errored)
        self.assertEqual(2, accounting.methods.skipped)

        self.assertEqual(19, accounting.subtests.total)
        self.assertEqual(13, accounting.subtests.passed)
        self.assertEqual(3, accounting.subtests.failed)
        self.assertEqual(1, accounting.subtests.errored)
        self.assertEqual(2, accounting.subtests.skipped)

        self.assertEqual(31, accounting.combined.total)
        self.assertEqual(17, accounting.combined.passed)
        self.assertEqual(7, accounting.combined.failed)
        self.assertEqual(3, accounting.combined.errored)
        self.assertEqual(4, accounting.combined.skipped)
        self.assertEqual('10f 17p 4ig', accounting.combined.baseline_string)

        for bucket in (accounting.combined, accounting.methods, accounting.subtests):
            self.assertEqual(
                bucket.total,
                bucket.failures_plus_errors + bucket.passed + bucket.skipped,
            )

        method_statuses = {
            node.name: node.status
            for node in accounting.nodes
            if not node.is_subtest
        }
        self.assertEqual(
            {
                'test_decorated_skip': 'SKIP',
                'test_duplicate_subtest_descriptions': 'PASS',
                'test_outer_failure_after_passing_subtests': 'FAIL',
                'test_plain_error': 'ERROR',
                'test_plain_fail': 'FAIL',
                'test_plain_pass': 'PASS',
                'test_plain_skip': 'SKIP',
                'test_subtests_all_pass': 'PASS',
                'test_subtests_one_fail': 'FAIL',
                'test_subtests_pass_fail_error': 'ERROR',
                'test_subtests_skip_and_fail': 'FAIL',
                'test_subtests_skip_middle': 'PASS',
            },
            method_statuses,
        )

        duplicate_base = "test_duplicate_subtest_descriptions (engine='same')"
        duplicate_names = sorted(
            node.name
            for node in accounting.nodes
            if node.is_subtest and node.name.startswith(duplicate_base)
        )
        self.assertEqual([duplicate_base, f'{duplicate_base} #2'], duplicate_names)

        skipped_subtests = [
            node
            for node in accounting.nodes
            if node.is_subtest and node.status == 'SKIP'
        ]
        self.assertEqual(2, len(skipped_subtests))
        self.assertTrue(
            any(node.name.startswith('test_subtests_skip_middle (case=2)') for node in skipped_subtests)
        )
        self.assertTrue(
            any(node.name.startswith('test_subtests_skip_and_fail (case=2)') for node in skipped_subtests)
        )

    def test_cli_smoke_records_real_subtest_file(self) -> None:
        """Run the baseline CLI against a real subtest-heavy unit module and inspect its outputs."""
        repo_root = Path(__file__).resolve().parents[1]
        SMOKE_OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix='run_', dir=str(SMOKE_OUTPUT_ROOT)))
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    str(repo_root / 'RunUnittestBaseline.py'),
                    '--target',
                    'UnitTests.test_ArmyInterceptionV2Unit',
                    '--name',
                    'smoke',
                    '--output-dir',
                    str(temp_dir),
                ],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
            self.assertIn('BASELINE_COUNTS=0f 18p 0ig\n', completed.stdout)
            self.assertIn('RETURN_CODE=0\n', completed.stdout)

            raw_text = (temp_dir / 'smoke_raw.txt').read_text(encoding='utf-8', errors='replace')
            summary_text = (temp_dir / 'smoke_summary.txt').read_text(encoding='utf-8', errors='replace')
            self.assertIn('SUBTEST_ACCOUNTING:', raw_text)
            self.assertIn('BASELINE_COUNTS=0f 18p 0ig\n', summary_text)
            self.assertIn('TOTAL_COUNT=18\n', summary_text)
            self.assertIn('METHOD_TOTAL=16\n', summary_text)
            self.assertIn('SUBTEST_TOTAL=2\n', summary_text)
            self.assertIn('RETURN_CODE=0\n', summary_text)

            parent_name = 'test_should_collect_city_army_after_round_end_before_general_intercept'
            self.assertIn(f"PASS\t{parent_name} (engine='v1_shared')\n", summary_text)
            self.assertIn(f"PASS\t{parent_name} (engine='v2_native')\n", summary_text)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
