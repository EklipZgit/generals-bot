import argparse
import json
import os
import subprocess
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import TextIO
from unittest.case import _SubTest


# D:\ is a small system recovery volume on this machine; never write output there.
DEFAULT_OUTPUT_DIR = Path(r'C:\cascade-debug-output\generals-bot')
VALID_STATUSES = {'PASS', 'FAIL', 'ERROR', 'SKIP'}
ExcInfo = tuple[type[BaseException], BaseException, TracebackType]


@dataclass(slots=True)
class RecordedNodeResult:
    """Recorded unittest node status for either a test method or one subTest iteration."""

    name: str
    status: str
    is_subtest: bool


@dataclass(slots=True)
class BucketCounts:
    """Status counts for one bucket of unittest method or subTest nodes."""

    total: int
    passed: int
    failed: int
    errored: int
    skipped: int

    @property
    def failures_plus_errors(self) -> int:
        """Return failures plus errors, matching the compact baseline format."""
        return self.failed + self.errored

    @property
    def baseline_string(self) -> str:
        """Return the canonical compact baseline count string."""
        return f'{self.failures_plus_errors}f {self.passed}p {self.skipped}ig'


@dataclass(slots=True)
class BaselineAccounting:
    """Combined and split unittest node accounting for a baseline run."""

    combined: BucketCounts
    methods: BucketCounts
    subtests: BucketCounts
    nodes: list[RecordedNodeResult]


class SubTestCountingTextTestResult(unittest.TextTestResult):
    """Text test result that records every method node and every subTest iteration node."""

    __slots__ = (
        'recorded_nodes',
        '_current_method_name',
        '_current_method_status',
        '_current_method_subtest_statuses',
        '_current_method_test',
        '_seen_node_names',
    )

    def __init__(
        self,
        stream: TextIO,
        descriptions: bool,
        verbosity: int,
        *,
        durations: int | None = None,
    ) -> None:
        """Initialize the text result and empty per-run node accounting state."""
        super().__init__(stream, descriptions, verbosity, durations=durations)
        self.recorded_nodes: list[RecordedNodeResult] = []
        self._current_method_name: str | None = None
        self._current_method_status: str | None = None
        self._current_method_subtest_statuses: list[str] = []
        self._current_method_test: unittest.TestCase | None = None
        self._seen_node_names: dict[str, int] = {}

    def _unique_node_name(self, base_name: str) -> str:
        """Return a stable unique node name, disambiguating repeated subtest descriptions."""
        count = self._seen_node_names.get(base_name, 0) + 1
        self._seen_node_names[base_name] = count
        if count == 1:
            return base_name
        return f'{base_name} #{count}'

    def _method_short_name(self, test: unittest.TestCase) -> str:
        """Return the bare method name used by the existing summary format."""
        return test.id().rsplit('.', 1)[-1]

    def _finalize_method_node(self, fallback_test: unittest.TestCase) -> None:
        """Record the parent method node using method callbacks plus subtest outcomes."""
        method_name = self._current_method_name
        if method_name is None:
            method_name = self._method_short_name(fallback_test)

        status = self._current_method_status
        if status is None:
            if 'ERROR' in self._current_method_subtest_statuses:
                status = 'ERROR'
            elif 'FAIL' in self._current_method_subtest_statuses:
                status = 'FAIL'
            else:
                status = 'PASS'

        self.recorded_nodes.append(
            RecordedNodeResult(
                name=self._unique_node_name(method_name),
                status=status,
                is_subtest=False,
            )
        )
        self._current_method_name = None
        self._current_method_status = None
        self._current_method_subtest_statuses = []
        self._current_method_test = None

    def startTest(self, test: unittest.TestCase) -> None:
        """Start tracking a parent method, finalizing any prior abnormally unclosed method."""
        super().startTest(test)
        if self._current_method_name is not None and self._current_method_test is not None:
            self._finalize_method_node(self._current_method_test)
        self._current_method_name = self._method_short_name(test)
        self._current_method_status = None
        self._current_method_subtest_statuses = []
        self._current_method_test = test

    def addSubTest(self, test: unittest.TestCase, subtest: _SubTest, err: ExcInfo | None) -> None:
        """Record one passed, failed, or errored subTest iteration."""
        super().addSubTest(test, subtest, err)
        if err is None:
            status = 'PASS'
        elif issubclass(err[0], test.failureException):
            status = 'FAIL'
        else:
            status = 'ERROR'
        sub_name = self._unique_node_name(f'{self._method_short_name(test)} {subtest._subDescription()}')
        self.recorded_nodes.append(RecordedNodeResult(name=sub_name, status=status, is_subtest=True))
        self._current_method_subtest_statuses.append(status)

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        """Record a skipped subtest immediately or mark the parent method as skipped."""
        super().addSkip(test, reason)
        if isinstance(test, _SubTest):
            sub_name = self._unique_node_name(
                f'{self._method_short_name(test.test_case)} {test._subDescription()}'
            )
            self.recorded_nodes.append(RecordedNodeResult(name=sub_name, status='SKIP', is_subtest=True))
            self._current_method_subtest_statuses.append('SKIP')
        else:
            self._current_method_status = 'SKIP'

    def addSuccess(self, test: unittest.TestCase) -> None:
        """Mark the parent method as passed."""
        super().addSuccess(test)
        self._current_method_status = 'PASS'

    def addFailure(self, test: unittest.TestCase, err: ExcInfo) -> None:
        """Mark the parent method as failed."""
        super().addFailure(test, err)
        self._current_method_status = 'FAIL'

    def addError(self, test: unittest.TestCase, err: ExcInfo) -> None:
        """Mark the parent method as errored."""
        super().addError(test, err)
        self._current_method_status = 'ERROR'

    def addUnexpectedSuccess(self, test: unittest.TestCase) -> None:
        """Count an unexpected success as a failed parent method node."""
        super().addUnexpectedSuccess(test)
        self._current_method_status = 'FAIL'

    def addExpectedFailure(self, test: unittest.TestCase, err: ExcInfo) -> None:
        """Count an expected failure as a skipped parent method node."""
        super().addExpectedFailure(test, err)
        self._current_method_status = 'SKIP'

    def stopTest(self, test: unittest.TestCase) -> None:
        """Finalize and record the parent method node after unittest finishes it."""
        super().stopTest(test)
        self._finalize_method_node(test)


def _bucket_counts(nodes: list[RecordedNodeResult]) -> BucketCounts:
    """Aggregate status counts for one list of recorded unittest nodes."""
    return BucketCounts(
        total=len(nodes),
        passed=sum(1 for node in nodes if node.status == 'PASS'),
        failed=sum(1 for node in nodes if node.status == 'FAIL'),
        errored=sum(1 for node in nodes if node.status == 'ERROR'),
        skipped=sum(1 for node in nodes if node.status == 'SKIP'),
    )


def compute_baseline_accounting(nodes: list[RecordedNodeResult]) -> BaselineAccounting:
    """Compute method, subtest, and combined node counts matching PyCharm baseline semantics."""
    method_nodes = [node for node in nodes if not node.is_subtest]
    subtest_nodes = [node for node in nodes if node.is_subtest]
    return BaselineAccounting(
        combined=_bucket_counts(nodes),
        methods=_bucket_counts(method_nodes),
        subtests=_bucket_counts(subtest_nodes),
        nodes=nodes,
    )


def _write_results_json(results_json_path: Path, nodes: list[RecordedNodeResult]) -> None:
    """Serialize recorded nodes at the worker/parent process boundary."""
    serialized_nodes: list[dict[str, object]] = [
        {'name': node.name, 'status': node.status, 'is_subtest': node.is_subtest}
        for node in nodes
    ]
    results_json_path.parent.mkdir(parents=True, exist_ok=True)
    results_json_path.write_text(json.dumps(serialized_nodes), encoding='utf-8')


def _read_results_json(results_json_path: Path) -> list[RecordedNodeResult]:
    """Read recorded worker nodes, returning an empty list when the worker crashed early."""
    try:
        payload: object = json.loads(results_json_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []

    if not isinstance(payload, list):
        return []

    nodes: list[RecordedNodeResult] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        name = item.get('name')
        status = item.get('status')
        is_subtest = item.get('is_subtest')
        if not isinstance(name, str) or not isinstance(status, str) or not isinstance(is_subtest, bool):
            continue
        if status not in VALID_STATUSES:
            continue
        nodes.append(RecordedNodeResult(name=name, status=status, is_subtest=is_subtest))
    return nodes


def _run_worker(args: argparse.Namespace) -> int:
    """Run the unittest target in-process and write subTest-aware node results as JSON."""
    results_json_path = Path(args._results_json)
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName(args.target)
    except Exception:
        _write_results_json(results_json_path, [])
        raise

    runner = unittest.TextTestRunner(
        stream=sys.stderr,
        verbosity=2,
        resultclass=SubTestCountingTextTestResult,
    )
    result = runner.run(suite)
    nodes = result.recorded_nodes
    _write_results_json(results_json_path, nodes)
    accounting = compute_baseline_accounting(nodes)
    print(
        'SUBTEST_ACCOUNTING: '
        f'BASELINE_COUNTS={accounting.combined.baseline_string} | '
        f'TOTAL={accounting.combined.total} '
        f'(methods={accounting.methods.total}: '
        f'{accounting.methods.failures_plus_errors}f {accounting.methods.passed}p {accounting.methods.skipped}ig; '
        f'subtests={accounting.subtests.total}: '
        f'{accounting.subtests.failures_plus_errors}f {accounting.subtests.passed}p {accounting.subtests.skipped}ig)',
        file=sys.stderr,
    )
    return 0 if result.wasSuccessful() else 1

def _write_summary(
    raw_path: Path,
    summary_path: Path,
    target: str,
    return_code: int,
    nodes: list[RecordedNodeResult],
) -> BaselineAccounting:
    """Write the stable baseline summary for every recorded method and subtest node."""
    accounting = compute_baseline_accounting(nodes)
    combined = accounting.combined
    methods = accounting.methods
    subtests = accounting.subtests

    lines: list[str] = [
        f'TARGET={target}',
        f'RAW_OUTPUT={raw_path}',
        f'RETURN_CODE={return_code}',
        f'BASELINE_COUNTS={combined.baseline_string}',
        f'TOTAL_COUNT={combined.total}',
        f'PASS_COUNT={combined.passed}',
        f'FAIL_COUNT={combined.failed}',
        f'ERROR_COUNT={combined.errored}',
        f'SKIP_COUNT={combined.skipped}',
        f'METHOD_TOTAL={methods.total}',
        f'METHOD_PASS_COUNT={methods.passed}',
        f'METHOD_FAIL_COUNT={methods.failed}',
        f'METHOD_ERROR_COUNT={methods.errored}',
        f'METHOD_SKIP_COUNT={methods.skipped}',
        f'SUBTEST_TOTAL={subtests.total}',
        f'SUBTEST_PASS_COUNT={subtests.passed}',
        f'SUBTEST_FAIL_COUNT={subtests.failed}',
        f'SUBTEST_ERROR_COUNT={subtests.errored}',
        f'SUBTEST_SKIP_COUNT={subtests.skipped}',
        f'TOTAL_DISCOVERED={methods.total}',
        '',
        'RESULTS:',
    ]
    for node in sorted(nodes, key=lambda item: item.name):
        lines.append(f'{node.status}\t{node.name}')

    lines.append('')
    lines.append('FAILING_OR_ERROR_TESTS:')
    for node in sorted(nodes, key=lambda item: item.name):
        if node.status in {'FAIL', 'ERROR'}:
            lines.append(f'{node.status}\t{node.name}')

    summary_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return accounting


def main() -> int:
    """Run a test module through the worker and write raw plus summarized baseline output."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--target', required=True)
    parser.add_argument('--name', required=False)
    parser.add_argument('--output-dir', default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument('--summary-path', default=None)
    parser.add_argument('--python-exe', default=sys.executable)
    parser.add_argument('--_worker', action='store_true')
    parser.add_argument('--_results-json', default=None)
    args = parser.parse_args()

    if args._worker:
        if args._results_json is None:
            parser.error('--_results-json is required in worker mode')
        return _run_worker(args)
    if args.name is None:
        parser.error('--name is required outside worker mode')

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_path = output_dir / f'{args.name}_raw.txt'
    summary_path = Path(args.summary_path) if args.summary_path is not None else output_dir / f'{args.name}_summary.txt'
    results_json_path = output_dir / f'{args.name}_nodes.json'
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    repo_root = Path.cwd()
    tests_path = repo_root / 'Tests'
    existing_pythonpath = env.get('PYTHONPATH')
    pythonpath_entries = [str(tests_path), str(repo_root)]
    if existing_pythonpath:
        pythonpath_entries.append(existing_pythonpath)
    env['PYTHONPATH'] = os.pathsep.join(pythonpath_entries)
    env['bypass_ui'] = 'True'

    command = [
        args.python_exe,
        str(Path(__file__).resolve()),
        '--_worker',
        '--target',
        args.target,
        '--_results-json',
        str(results_json_path),
    ]
    with raw_path.open('w', encoding='utf-8', errors='replace') as raw_file:
        completed = subprocess.run(
            command,
            cwd=repo_root,
            env=env,
            stdout=raw_file,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

    nodes = _read_results_json(results_json_path)
    results_json_path.unlink(missing_ok=True)
    accounting = _write_summary(raw_path, summary_path, args.target, completed.returncode, nodes)
    print(f'RAW_OUTPUT={raw_path}')
    print(f'SUMMARY={summary_path}')
    print(f'BASELINE_COUNTS={accounting.combined.baseline_string}')
    print(f'RETURN_CODE={completed.returncode}')
    return completed.returncode


if __name__ == '__main__':
    raise SystemExit(main())
