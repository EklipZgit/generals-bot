---
name: enpath-variant-tests
description: Create or convert continuation tests into multi-enemy-path branching-response tests (enpath variants), where one imported board state is replayed against several scripted enemy lines and the bot must choose the correct response to each. Use when the user asks for enpath variants, enemy-path variations, or branching response tests.
argument-hint: "<test or live-game turn> <enemy path variants>"
allowed-tools:
  - read
  - grep
  - glob
  - exec
  - edit
  - write
triggers:
  - user
  - model
---

# Enpath variant / branching-response tests

Use this pattern when the user asks to create a multi-enemy-path-variation test, an
`enpath` variant test, or a branching-response test, or asks to convert an existing
continuation test into one.

The canonical example is
`Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_abuse_loop_for_offense_evasion`.

## Purpose

An enpath variant test pins one visible board state and scripts several plausible enemy
continuations. The bot under test must choose its own correct response in every branch.
This is for situations where the right friendly move depends on enemy information that
becomes visible only after the branch begins.

## Construction workflow

1. Import the live turn once with the normal continuation importer (see
   `import-continuation-tests`). Do not hand-copy txtmaps.
2. Keep one test method. Inside it, loop over variant tuples and wrap each iteration in
   `with self.subTest(enPath=<stable-case-name>):`.
3. Reload both maps inside every iteration. The simulator mutates map state, so each
   branch needs fresh objects:

   ```python
   map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, turn, fill_out_tiles=True)
   rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=turn)
   simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
   ```

4. Queue exactly one scripted enemy line actively for that branch:

   ```python
   simHost.queue_player_moves_str(enemyGeneral.player, enPath)
   ```

   `queue_player_moves_str` expands straight compressed segments (`12,10->12,12` becomes
   the intermediate one-tile moves), but it cannot turn a diagonal jump into a path.
   Separate independent turn sequences with two spaces and use `none` for a no-op turn.
5. Keep the real replay enemy line as a comment for reference if it is useful, but do not
   leave it active alongside the variant line.
6. Keep friendly proof queues commented out. Put the intended friendly line in the variant
   tuple as `frProof` (or equivalent) and leave a commented queue line:

   ```python
   # proof, but these are the moves we should be asserting get played roughly.
   # simHost.queue_player_moves_str(general.player, frProof)
   ```

   Before reporting a behavioral pass, verify that this friendly proof queue is still
   commented out. An opponent's scripted moves may stay active; the bot under test must
   choose its own moves.
7. Instantiate the bot after all queues are configured, then run the sim once per branch.
8. Assert per-turn moves with `simHost.set_move_assertions([...])` whenever the exact route
   matters; use end-state/economic assertions only when timing flexibility is intentional.

## Proof visibility rule

`# proof` lines are targets, not verbatim contracts. A valid proof may diverge from the
base line only on the turn after the enemy or visible map state diverges. When adding a
new branch, copy the base proof unchanged until the first turn where the enemy's visible
moves actually differ, then write the correct reaction from that turn onward. Do not write
proofs requiring the bot to anticipate unseen enemy choices.

## Variant tuple shape

Prefer one tuple per branch with a stable branch name, the enemy path, and the friendly
proof line:

```python
for enPathName, enPath, frProof in [
    ('enemy_forward', '12,10->12,11->14,11', ''),
    ('enemy_retreat_then_flank', '12,10->12,9->13,9', ''),
]:
    with self.subTest(enPath=enPathName):
        ...
```

Use empty proof strings only while the user is still deriving the correct friendly lines;
leave the queue commented out in all cases. Once proofs are known, fill the tuple entries,
still without activating the queue for normal validation.

## Resume-state requirement

If the branch logic depends on cross-turn state, verify that the txtmap round-trips it
before writing behavior assertions. For enemy movement prediction this includes at least:

- exact `player.last_move` metadata when available,
- `Army.last_moved_turn` / `last_seen_turn` in the serialized `Armies` entry,
- expected enemy paths already present on the tracked army.

When a fixture predates a newly added serialization key but the correct historical value
is known from the replay, backfill only the copied fixture under
`Tests/GameContinuationEntries` using the new canonical serialization format. Never edit
the original grouped live-game log artifacts.

Add a small fixture-state assertion at test start when missing state would silently make
the branch meaningless (for example, assert the exact enemy last move coordinates and the
tracked army's last-moved turn). Keep these as setup invariants, not substitutes for the
eventual behavior assertions.
