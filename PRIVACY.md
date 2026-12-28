# Privacy & Data Corrections

This repository is a personal, non-commercial archive of **publicly available Kaggle Public Leaderboard** data. It is not affiliated with Kaggle.

## What is stored

For each tracked competition, the repository stores:

- competition slug / title
- date of the snapshot
- `team_id`, team display name, rank, score

The data is fetched from Kaggle's Public Leaderboard API. At the time of fetching it is publicly visible on Kaggle.

## Purpose

The data is used only to:

- show rank/score changes over time;
- generate README cards and a small Streamlit dashboard;
- keep a short historical record for comparison.

No advertising, profiling, or sale of data is involved.

## Retention

- Full daily snapshots: kept for the configured `fetch.keep_snapshots` period (currently 14 days), then pruned automatically.
- `history.csv`: keeps the top `fetch.history_top` teams per day (currently 2000) plus the repository owner's tracked teams.

## Name corrections and removal requests

If your team name appears in this archive and you want it corrected or removed:

1. Open an issue titled **“Data correction request”** (or contact the maintainer through GitHub).
2. Include the `team_id`(s), the competition slug, and the display name you want.
3. We may ask you to confirm the request from your Kaggle profile.

We handle requests as follows:

- **Rename** (default): the `team` field for the given `team_id` is replaced in current history and snapshot files; the rank/score history is preserved. Future snapshots also apply the correction.
- **Redact**: the name is replaced with `Redacted`.
- **Removal**: possible when specifically required. Note that removing rows can leave gaps in the leaderboard history and change rank comparisons; rename/redact is preferred.

Corrections are recorded in [`data/name_overrides.json`](data/name_overrides.json) by `team_id` only. Old names are not stored in that file.

## Git history and third-party copies

Correcting the current files does **not** erase the old name from earlier Git commits, forks, or copies that others have already cloned. If you require the Git history to be rewritten as well, contact the maintainer; this is a heavier operation (it rewrites commit hashes and cannot guarantee removal from third-party copies).

## Contact

Please use the GitHub issue tracker of this repository (issue title: “Data correction request”). Do not include sensitive personal information beyond the team name/ID needed to locate the rows.

_Last updated: 2026-12-28._
