# Replay fixtures for general-prediction analysis

Committed export artifacts for `ScanReplaysForGeneralPrediction.py` so
replay-driven analyses run without re-exporting from generals.io.

Each `<replay_id>/` directory is an `export_replay` cache:
- `start.txtmap` — turn-1 map dump incl. per-player generals in the footer
- `moves.json` — `{"moves": {player: queue_player_moves_str}, "end_turn": n}`
- `replay.gior` — raw server replay blob (for reference/re-export checks)

## Contents

| replay | mode | players | notes |
|---|---|---|---|
| `aDGJc7F9T` | 1v1 | 2 | smoke fixture: p0→236 eval turns, p1→19 eval turns, 0 errors; emergence stream verified event-for-event against the live game log |
| `m_3VvG4kR` | classic (8p FFA) | 8 | FFA fixture: multi-enemy eval — p1v7→358 eval turns, p1v3→8 |

## Usage

```powershell
# rerun the metrics scan entirely offline against these fixtures:
.\.venv\Scripts\python.exe LiveGameAnalysis\ScanReplaysForGeneralPrediction.py `
    --manifest LiveGameAnalysis\ReplayFixtures\manifest.txt `
    --exports-dir LiveGameAnalysis\ReplayFixtures `
    --modes 1v1,classic --perspectives all `
    --min-emergences 3 --min-valid 10 --tile-dump `
    --out C:\cascade-debug-output\generals-bot\fixture-rescan
```

`--exports-dir` can point anywhere; missing replay IDs still export fresh
into that directory.

- `manifest.txt` — the two committed fixtures
- `manifest-300-1v1.txt` — the 300-replay 1v1 corpus used for the
  elimination-threshold analysis (replays not in this folder export on
  demand)
- `manifest-60-classic.txt` — the 60-replay FFA/classic validation corpus

## Adding fixtures

```powershell
.\.venv\Scripts\python.exe LiveGameAnalysis\ScanReplaysForGeneralPrediction.py `
    --replay-ids <id> --modes <mode> --out <tmpdir>
# then copy <tmpdir>\exports\<id>\{start.txtmap,moves.json,replay.gior}
# into ReplayFixtures\<id>\ and append the id to manifest.txt
```

Keep fixtures small: each trio is ~20-35KB. Do not commit generated
`general_prediction_*.csv` outputs (the metrics CSV for the 300-game corpus
is ~4.5GB).
