---
name: test-file-baselines
description: Add or take a terse pass/fail/ignore baseline entry for one specific unittest file, consolidating the file's baseline history at the bottom.
allowed-tools:
  - read
  - grep
  - glob
  - exec
  - edit
triggers:
  - user
  - model
---

# Test file baselines

Use this when asked to add, take, or update a test baseline for specific test files.
This is for one named unittest module/file at a time, never the whole `Tests/` folder.

## Canonical baseline line

Every new baseline entry is exactly one comment at the bottom of the test file:

```python
# <Nf>f <Np>p <Nig>ig <yy-mm-dd> <terse description>
```

Example:

```python
# 65f 90p 5ig 26-12-04 after checking pruned general-defense deadlines before waiting
```

- `Nf` = unittest failures **plus errors**. The format has no separate error bucket.
- `Np` = passed test-method and subTest-iteration nodes.
- `Nig` = skipped/ignored test-method and subTest-iteration nodes. Use `0ig` when there are none.
- All three counts use PyCharm's `methods + subtests` node model, matching historical baselines.
- Date uses two-digit year: `26-12-04`, never `2026-12-04`.
- Description is about 10 words or fewer. Say whether this is a pre-change baseline
  or the current state after a fix.
- No multi-line count blocks, comparison paragraphs, log-file notes, or trailing
  metadata. Those details belong in the final report, not the baseline history.

## Workflow

1. Identify the exact test file and unittest target, for example:
   - `Tests/test_Defense.py` -> `Tests.test_Defense`
   - `UnitTests/test_BotExpansionOps.py` -> `UnitTests.test_BotExpansionOps`

2. Find existing baseline comments in that file. They usually start with count-like
   prefixes such as `# 81f 150p 5ig`, `# 45f 54p`, or older hyphen/comma variants.
   Preserve their existing order and wording unless the user explicitly asks for
   reformatting.

3. Move every baseline-history block to the absolute bottom of the file, after all
   test methods and after any `if __name__ == '__main__': unittest.main()` block.
   Keep contiguous explanatory continuation lines with their entry. Never leave
   baseline comments in the middle where later test methods get appended after them.
   If a file has no baseline header, add a short one such as:

   ```python
   # Defense baseline history
   ```

4. Run the whole target test file/module, not selected tests only:

   ```powershell
   .\.venv\Scripts\python.exe RunUnittestBaseline.py --target Tests.test_Defense --name defense_before_some_change
   ```

   A nonzero process exit is expected when the module has failing tests; do not treat
   that alone as a failed baseline run. The raw output and summary are written under
   `C:\cascade-debug-output\generals-bot`.

5. Read `BASELINE_COUNTS=` emitted by `RunUnittestBaseline.py` in its stdout and in
   `<name>_summary.txt`. Optionally cross-check the `SUBTEST_ACCOUNTING:` footer in
   `<name>_raw.txt`, including the `METHOD_*` and `SUBTEST_*` breakdowns:

   ```powershell
   Select-String -Path C:\cascade-debug-output\generals-bot\defense_before_some_change_summary.txt -Pattern '^BASELINE_COUNTS='
   Select-String -Path C:\cascade-debug-output\generals-bot\defense_before_some_change_raw.txt -Pattern '^SUBTEST_ACCOUNTING:'
   ```

   `BASELINE_COUNTS=<Nf>f <Np>p <Nig>ig` is already in canonical form. `Nf`, `Np`,
   and `Nig` count every test-method node plus every individual `self.subTest(...)`
   iteration node, matching PyCharm and this repo's historical baselines.

   Never calculate `Np` as `Ran N - failures - errors - skipped` from the raw unittest
   footer. `Ran N` counts test methods only, while `failures` and `errors` include
   individual subtest iterations, so that subtraction undercounts passes and breaks the
   total invariant on any file using `self.subTest(...)`.

6. Append the new canonical line as the final baseline entry, keeping oldest entries
   first and newest last. Then compile-check the edited file:

   ```powershell
   python3.14 -m py_compile Tests\test_Defense.py
   ```

7. In the final response, report the exact line added and the raw output filename.
   If the test run did not complete, do not add a baseline entry.

## Description style examples from existing baselines

Use the same terse style as these existing entries:

```python
# 47f 52p pre max-set generation fixes
# 45f 54p after max-set generation dominance/prio fixes
# 34f 53p 4s 11/19 before pct85-scaled knapsack freed-turn tiebreak
# 35f 56p 5s 12/4 pre-change baseline before knapsack-plan-persistence
# 98f 74p threatDist and depthDist swapped
# 87f 84p realDist moved first
# 40f, 39p 8s after redoing neutral city gather safety calculations
```

Those older examples are useful for wording, but several predate the canonical
`Nf Np Nig yy-mm-dd` shape. New entries must use `ig` and the two-digit-year date.

Good current-format examples:

```python
# 65f 90p 5ig 26-12-04 after checking pruned general-defense deadlines before waiting
# 49f 45p 9ig 26-12-04 after max-set generation dominance/prio fixes
# 19f 17p 7ig 26-12-04 after max-set generation dominance/prio fixes
# 15f 27p 4ig 26-11-17 after all-in incident fixes
# 1f 14p 0ig 26-12-04 after FFG countdown fix
# 75f 76p 22ig 26-11-12 scoped gather scoring flag-on rerun
```

Do not write entries like this anymore:

```python
# 2026-12-04: 90 passed, 64 failed, 1 errored, 5 skipped (160 test methods).
# Full Tests.test_Defense run, after checking ...
# Log: some_raw_output.txt
```
