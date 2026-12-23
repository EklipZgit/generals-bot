# Agent Rules

## Bugfix style

For bugfixes, find and tweak the **existing** code path that should have
handled the scenario — do NOT add new branching paths/subsystems for specific
scenarios unless told otherwise. If existing logic should have covered the
case (e.g. `DangerAnalyzer` already flags the threat), fix why that path
missed it instead of bolting on a parallel check.

Do not add new log entries (`bot.info`, `viewInfo.add_info_line`, `logbook`)
for basic bugfixes. The viewInfo rule below covers genuine **new** decision
points a change introduces, not ordinary bugfix tweaks — if the fix just
makes an existing path behave correctly, no new logging is warranted.

## Move-selection consistency, priority, and vetoes

- **Consistency:** bot behavior must be stable across turns. If a move or
  plan was the best choice under the visible board state, do not switch to a
  different target/route or oscillate back and forth on later turns unless
  genuinely new, previously unpredictable information meaningfully changes
  the board state. Advancing to the next step of the same plan is consistent;
  move loops, target thrashing, and aimless reversals are not. New logic must
  preserve deterministic tie-breaking and stable commitments.
- **Priority changes require explicit user confirmation:** priority is
  controlled by whether a move checker can return non-null and by where that
  checker call is placed in the move-selection sequence. Adding a non-null
  checker, changing when one returns non-null, reordering checker calls, or
  adding an early return is a priority change. For most value-bearing
  behavior, output a `GatherCapturePlan` or equivalent valued tile plan that
  gets knapsacked with the main expansion phase so it competes by value
  instead of silently taking precedence through call order.
- **No post-selection prevention:** never prevent a move from happening after
  it has been chosen. Constraints that would invalidate a move must be
  represented before selection through blocked-tiles-aware candidate
  generation and pathing, so the same picker can choose a different legal
  move or target instead. Never turn a selected capture into a no-op after
  selection; if one city-capture move is invalid, the city-capture picker
  must reject that target during candidate evaluation and choose another
  legal city/capture move in the same selection pass rather than blocking
  all city captures.
- **No selected-move vetoes that return no move:** once a move or valued plan
  has won selection, downstream code must not veto it, replace it with
  `None`, or deliberately end the turn unless immediate lethal general
  defense requires it. If new information truly invalidates the selected
  move, the selection inputs must be corrected and selection re-run so
  another useful move can win.
- **A failed priority branch must fall through:** if a priority checker or
  mode-specific branch (city capture, FFA economy, all-in, gather, defense,
  exploration) fails to produce its preferred move, it must return control
  to the ordinary move-selection pipeline. It may only return `None` as a
  deliberate pass when no valuable move can accomplish anything before the
  round end; inability to afford the exact preferred target is **not** proof
  that no useful move exists. Waiting early in a city/first-25 plan is the
  rare exception, not a pattern to copy.

## Cross-turn state must round-trip through txtmap

ANYTHING stateful stored between turns that can influence a future turn MUST
be serialized to txtmap and restored by the matching deserializer. A
continuation/resume must reconstruct the same decision-relevant state as the
original uninterrupted run. Pure caches are exempt only when they are just
performance/recomputation caches and should normally recalculate the same
values from already-available state; if losing the stored value can change
behavior, it is state, not a cache, and must round-trip through txtmap.

## Test placement

- **Test placement is determined by execution scope, not by fixture use:**
  any test that directly calls a helper/algorithm and asserts its result
  without running the bot's main decision-tree logic and per-turn analyzers
  is a unit test and belongs in `UnitTests/`, never in `Tests/`. This
  includes direct helper tests that load a real continuation fixture solely
  to construct inputs. `Tests/` is reserved for behavioral
  continuation/replay/sim tests that advance game turns through the bot's
  real move-selection pipeline.
- **Mock-heavy tests of internal implementation details** (patched
  collaborators, fake tiles/moves/paths, wiring assertions about which helper
  was called with which args) belong in `UnitTests/`, never in `Tests/`.
  Mock-heavy wiring tests are the **least valuable** kind of test — they
  cement whatever implementation existed when written and break precisely
  when the design is fixed correctly — so keep them minimal and prefer
  asserting behavior/contracts over mocking internals.
- **Tests in `UnitTests/` must never run expensive full-game-simulation
  work:** no `SimTestBase` game runs, no full move-selection pipeline turns,
  and no continuation simulations that advance game turns through bot
  decision-making. They may use real fixtures or lightweight bot/map setup
  when needed as inputs to a direct algorithm/unit call, but the entire
  `UnitTests/` folder must run rapidly (seconds) so it can be used as a real
  gate — if a test needs game-turn simulation or the main decision tree, it
  belongs in `Tests/`.
- **The game-simulation-level tests under `Tests/` are never run as a whole**
  because they take days. Never run the full `Tests/` folder as validation;
  run only the specific test modules/cases relevant to your change, and use
  `RunUnittestBaseline.py` diffing when you must touch a broadly-shared code
  path.
- **Regression tests must fail honestly:** never use
  `unittest.expectedFailure`, xfail-style markers, or `self.skipTest(...)` to
  hide an imported reproduction whose correct behavior is not yet implemented.
  Imported regression tests must assert the correct behavior and remain
  ordinary failing tests until the production fix lands. A red failing test is
  the desired state; do not convert it to expected-failure/skip just to make
  test output green.

## Test baselines and subTest accounting

Baseline counts follow PyCharm's `methods + subtests` model. Use
`RunUnittestBaseline.py` and its `BASELINE_COUNTS=` output (also available in
`<name>_summary.txt` and the `SUBTEST_ACCOUNTING:` raw-output footer). Never
derive passes as `Ran N - (failures + errors) - skipped` from raw unittest
footers: `Ran N` counts methods only, while failure/error counts include
individual `self.subTest(...)` iterations.

## Game economics

Before changing gather/expansion/move-planning/offense/defense/all-in code —
and regularly while reasoning about any move-selection decision — re-read the
economic axioms of the game in `ECONOMY_README.md` (repo root) and treat
violations of them as bugs: gather-vs-expand efficiency by tile size,
orphaning rules, the FlowAnalyzer flow model, and the
playing-safely-when-winning axioms (idle-large-army binary rule,
contested-city swing math, the +25 real-economy all-in threshold, race math
vs flank liability). When you discover new axioms while debugging live games,
codify them into that file.

Use the [econ value-per-turn bands](ECONOMY_README.md#econ-value-per-turn)
when comparing plans: about 2.2 v/t for spending the rest of the round
capturing enemy tiles; above about 2.5 v/t is extreme value.

## Terminology

Use the user's terminology and names already established in the relevant code
in explanations, docs, logs, and new identifiers. Check the
[move-planning glossary](ECONOMY_README.md#move-planning-glossary) and the code
first; if the term or its meaning is still unclear, ask the user rather than
inventing a name. Add confirmed terms to the glossary when useful.

## Gather leaf move ordering vs gather-plan membership

**When a bad tile is included in a gather plan (or a good tile is missing
from it), the problem is always in the gather plan construction — the forest
builder, its knapsack/prune passes, and their matrix/negative/skip inputs —
and never in leaf selection.** Leaf selection cannot change the outcome of
what tiles are gathered: it runs after the forest is fully built and fixed,
and chooses only which leaf of that forest moves first. The correct debugging
workflow for any gather-composition problem is to go straight to forest
construction and its inputs, trace why the tile was included or excluded
there, and fix it there. Reserve leaf-ordering analysis for the one case it
owns: the forest membership is correct, but the leaves are being executed in
the wrong order.

- `Gather.get_tree_moves` / `BotGatherOps.get_tree_move_default` value funcs
  (including `leafMoveSelectionValueFunc` and the legacy
  `GatherCapturePlan.value_func`) only choose the next/order of leaf moves
  inside an already-built, already-pruned gather forest. They do not choose,
  add, remove, protect, or economically weight the tiles in that gather plan.
  The ordering func still chooses the move played this turn and can affect
  future board state/replanning indirectly.
- Gather-plan membership is determined upstream by tree construction
  (`build_mst`, PCST/knapsack/max-set gather), negative/skip/priority inputs,
  and `prune_mst_*` passes. To change which tiles are in the gather plan,
  change those construction/pruning inputs or outputs; use leaf-move ordering
  only when the membership is correct but the execution order is wrong.
- Do not confuse gather-tree leaf ordering with frontier
  `bot.leafMoves`/`captureLeafMoves`: those are expansion edge candidates and
  may be inputs to gather-plan extension, but they are not the gather
  leaf-move ordering selector.

## #proof move lines in replay tests

A `# proof:` / `#proof` comment above `queue_player_moves_str` records the
human-derived move line the bot *should* play in that scenario. Do NOT expect
a proof line to be playable verbatim:

- The bot cannot read minds. A proof line may only diverge from the
  replay/proof moves on the turn **after** the enemy (or the map state)
  visibly diverges — up to that turn the bot sees the same situation that
  produced the proof, so any earlier divergence by the bot is a real bug,
  and any divergence *expected* of the bot before enemy information changes
  is impossible.
- When writing a proof for a new enemy path variant, keep the proof identical
  to the base proof until the turn the enemy's moves actually differ, then
  write the *correct reaction* from that turn on. A proof that requires the
  bot to anticipate an unseen enemy choice is invalid and will never be
  reachable by any bot, however good.
- The proof is a target, not a contract: when the bot fails it, debug *why*
  the correct move was not selected (threat evaluation, plan selection,
  post-selection vetoes), not why the proof was wrong — unless the proof
  violates the visibility rule above.
- Before counting any replay test developed in this session that went from
  failing to passing, inspect the current test source and verify that its
  friendly `# proof:` / `#proof` move-queueing calls (such as
  `queue_player_moves_str(general.player, ...)`) are commented out. The user
  may have enabled them to validate the proof and forgotten to turn them off
  or mention it. If enabled, comment them out and rerun before reporting a
  pass. An opponent's scripted moves may stay queued; the bot under test must
  choose its own moves.

## Per-turn move assertions in sim tests

When a test expects the bot to put an army on a specific tile on a specific
turn, assert **every** turn's move — not just the end state — so the failure
surfaces at the exact turn the bot goes off-route instead of many turns later
as a lost city or a dead general. Use `simHost.set_move_assertions([...])`
before `run_sim`:

```python
simHost.set_move_assertions([
    (map.At(3,4), map.At(3,5)),            # exact source->dest this turn
    (map.At(3,5), map.At(2,5)),
    (None, map.At(2,6)),                   # any source, must land on 2,6
    (map.At(2,6), None),                   # must depart 2,6, any dest
    map.At(2,7),                           # bare tile = dest; source is
    map.At(3,7),                           # chained from previous tile
    ([map.At(3,7), map.At(4,7)],           # iterables on a tuple side =
     [map.At(4,7), map.At(5,7)]),          # "any of these" (timing wobble)
    None,                                  # no assertion this turn
])
```

- Bare `Tile` elements chain: each asserts the move's dest and, when the prior
  element resolved to a concrete dest, also that the source is that tile —
  write a hop route as a flat tile list.
- Anywhere a `Tile` is accepted, an `(x, y)` coordinate pair works too
  (including bare chaining elements and inside iterable sides) — prefer coord
  pairs for readability, eg `[((15, 10), (14, 10)), (14, 11), (14, 12)]` for
  a hop route.
- `None` inside a tuple side is a wildcard; `None` as an element skips the
  turn and resets the chain.
- It asserts the move the bot *submitted* (`sim.moves`), so a move later
  cancelled by a mutual attack still counts as the decision made.
- Failures raise `AssertionError` with the sim turn and expected-vs-actual
  move — the test name plus that turn tells you exactly where to look in the
  log.

## Game-result analysis tooling layout

Root `.ps1` files are only user-facing CLI/workflow entrypoints
(`game-result-analysis-utils.ps1`, `ScanRecentGamesForFogDesyncs.ps1`,
`GetLogsForScopeByTurn.ps1`, `CompareLogsWithoutTimes.ps1`, `run-bot.ps1`,
`linecounter.ps1`). Do not add internal helper scripts at the repo root. Importer-internal
PowerShell formatting/classification helpers live in
`game-result-analysis-utils-helpers/`; Node replay-dump helpers live in
`ReplayTools/`; Python live-game analysis helpers live in `LiveGameAnalysis/`;
PowerShell/Pester tests live under `Tests/PowerShell/`.

Generated continuation-test replay move lines must not hardcode player indexes:
1v1 uses `general.player`/`enemyGeneral.player`, exact 2v2 uses
`general.player`/`allyGen.player`/`enemyGeneral.player`/`enemyAllyGen.player`,
and FFA or larger team games use `self.get_player_index_by_name(map, '<username>')`
for non-bot players. Recorded move paths use same-axis multi-tile shorthand.

## Fundamental decision logging (viewInfo)

Any time you add or change code that alters a **fundamental decision** the bot
makes — committing to or aborting an attack/plan, vetoing or overriding a move
another system already evaluated, switching modes/phases, or releasing a
committed plan — the verdict and its reason **must** be emitted via
`bot.viewInfo.add_info_line` (or `bot.info` for banner-level decisions), not
only `logbook.info`.

This matters **most** when another system already logged the opposite verdict
earlier in the same turn: e.g. a QK "kill race chance 1.000" line followed by
silence when a different system vetoes the attack makes the turn log read as
incoherent. The veto/override itself must appear in viewInfo so the log shows
*why* the advertised move did not happen.

Notes:

- `viewInfo.add_info_line` already calls `logbook.info`, so the text log loses
  nothing — prefer it over bare `logbook.info` for any decision line.
- Keep `logbook.info` for verbose math/geometry diagnostics, and keep
  per-candidate spam guards (eligible-only) intact.
- Keep each rendered `viewInfo.add_info_line` line to about 50 characters or
  fewer so it doesn't scroll off the side. Split longer messages into short
  lines and put verbose details in `logbook`.
- This mirrors the `--- Fundamental decision logging (viewInfo) ---` section
  in `.windsurfrules`.

## Reporting added log lines

When you finish work that added viewInfo decision lines, the final message to
the user must call out each new line in bold, in the form:

> **"I added 'sample log line' to view info output to show when X occurs"**

Quote the actual emitted string, so the user can decide whether to keep it,
tweak the wording, or decide the logging isn't worth having.
