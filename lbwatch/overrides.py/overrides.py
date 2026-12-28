"""队名更正表：data/name_overrides.json + 历史 CSV 重写。

为什么按 team_id 而不是按名字：
  - team_id 在 Kaggle 是稳定的，名字可能被选手改掉；
  - 按 id 精确匹配，不会误改同名队伍；
  - 表项只影响指定队伍，适合“精确处理每个请求”。

表结构：
  {
    "updated": "2026-12-28",
    "overrides": {
      "17403532": {"name": "New Name", "action": "rename", "date": "2026-12-28"}
    }
  }

action: rename（改名）/ redact（改成 Redacted）。删除行不在这里自动做，
因为会破坏榜单名次连续性；需要删除时单独处理。
"""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

OVERRIDES_REL = Path("data") / "name_overrides.json"
REDACTED = "Redacted"


def load_overrides(root: Path) -> dict[str, dict]:
    p = Path(root) / OVERRIDES_REL
    if not p.exists():
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            payload = json.load(f)
    except Exception:
        return {}
    overrides = payload.get("overrides") if isinstance(payload, dict) else None
    if not isinstance(overrides, dict):
        return {}
    return {
        str(tid): rec
        for tid, rec in overrides.items()
        if isinstance(rec, dict) and rec.get("name")
    }


def save_overrides(root: Path, overrides: dict[str, dict], date: str | None = None) -> Path:
    p = Path(root) / OVERRIDES_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated": date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "overrides": overrides,
    }
    with open(p, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return p


def name_mapping(overrides: dict[str, dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for tid, rec in (overrides or {}).items():
        if rec.get("action") in (None, "rename", "redact") and rec.get("name"):
            out[str(tid)] = str(rec["name"])
    return out


def apply_overrides(df: pd.DataFrame, overrides: dict[str, dict]) -> pd.DataFrame:
    """把 DataFrame 里命中 team_id 的 team 字段替换成更正后的名字。"""
    mapping = name_mapping(overrides)
    if not mapping or df is None or df.empty:
        return df
    out = df.copy()
    ids = out["team_id"].astype(str)
    mask = ids.isin(mapping)
    if mask.any():
        out.loc[mask, "team"] = ids[mask].map(mapping)
    return out


def _rewrite_csv(path: Path, mapping: dict[str, str], dry_run: bool) -> int:
    """按行重写 CSV，只改 team_id 命中的 team 字段。返回改动行数。"""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            lines = f.readlines()
    except Exception:
        return 0
    if not lines:
        return 0
    try:
        header = next(csv.reader([lines[0]]))
        id_idx = header.index("team_id")
        team_idx = header.index("team")
    except (StopIteration, ValueError):
        return 0

    changed = 0
    new_lines = list(lines)
    for i, line in enumerate(lines[1:], start=1):
        if not line.strip():
            continue
        try:
            row = next(csv.reader([line]))
        except Exception:
            continue
        if len(row) <= max(id_idx, team_idx):
            continue
        new_name = mapping.get(row[id_idx])
        if new_name is None or row[team_idx] == new_name:
            continue
        row[team_idx] = new_name
        buf = io.StringIO()
        csv.writer(buf, lineterminator="").writerow(row)
        ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
        new_lines[i] = buf.getvalue() + ending
        changed += 1

    if changed and not dry_run:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.writelines(new_lines)
        os.replace(tmp, path)
    return changed


def _rewrite_latest(path: Path, mapping: dict[str, str], dry_run: bool) -> int:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    changed = 0
    for item in payload.get("tracked") or []:
        tid = str(item.get("team_id"))
        if tid in mapping and item.get("name") != mapping[tid]:
            item["name"] = mapping[tid]
            changed += 1
    if changed and not dry_run:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    return changed


def rewrite_all(root: Path, overrides: dict[str, dict], dry_run: bool = False) -> dict:
    """重写 data/ 下所有 history/snapshot/latest，只改命中的 team 字段。"""
    mapping = name_mapping(overrides)
    if not mapping:
        return {"files": 0, "rows": 0}
    data_dir = Path(root) / "data"
    files = 0
    rows = 0
    if not data_dir.exists():
        return {"files": 0, "rows": 0}

    for slug_dir in sorted(data_dir.iterdir()):
        if not slug_dir.is_dir():
            continue
        hist = slug_dir / "history.csv"
        if hist.exists():
            n = _rewrite_csv(hist, mapping, dry_run)
            if n:
                files += 1
                rows += n
        snap_dir = slug_dir / "snapshot"
        if snap_dir.exists():
            for snap in sorted(snap_dir.glob("*.csv")):
                n = _rewrite_csv(snap, mapping, dry_run)
                if n:
                    files += 1
                    rows += n
        latest = slug_dir / "latest.json"
        if latest.exists():
            n = _rewrite_latest(latest, mapping, dry_run)
            if n:
                files += 1
                rows += n
    return {"files": files, "rows": rows}


def correct_team(
    root: Path,
    team_ids: list[str],
    name: str,
    action: str = "rename",
    dry_run: bool = False,
) -> dict:
    """添加/更新 override，并重写所有历史文件。返回统计。"""
    ids = sorted({str(t).strip() for t in team_ids if str(t).strip()})
    if not ids:
        raise ValueError("team_ids 不能为空")
    if action not in ("rename", "redact"):
        raise ValueError("action 只能是 rename / redact")
    if action == "redact":
        name = REDACTED
    name = name.strip()
    if not name:
        raise ValueError("name 不能为空")

    overrides = load_overrides(root)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for tid in ids:
        overrides[tid] = {"name": name, "action": action, "date": today}
    if not dry_run:
        save_overrides(root, overrides, today)
    stats = rewrite_all(root, overrides, dry_run=dry_run)
    return {
        "overrides": len(ids),
        "name": name,
        "action": action,
        "dry_run": dry_run,
        **stats,
    }
