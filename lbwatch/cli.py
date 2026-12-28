"""命令行入口：

    python -m lbwatch run                          # 真实抓取（需 Kaggle 凭证）
    python -m lbwatch demo                         # 合成数据演示（无需凭证）
    python -m lbwatch card                         # 仅根据现有数据重新生成卡片
    python -m lbwatch backfill <slug>:<dates>      # 回填已有快照，dates 形如 2026-12-08,2026-12-09
    python -m lbwatch correct-team --team-id 123 --name "New Name" [--dry-run]
                                                   # 按 team_id 精确更正历史队名（不删行）
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from lbwatch import config, demo, diff, fetch, overrides, readme, store, svgcard

# Windows 控制台默认 GBK，会编码不了 emoji 报告；统一到 UTF-8（Actions 上无害）
for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

ROOT = Path(__file__).resolve().parents[1]  # 仓库根目录（data/ 在这里）


def _load_prev(slug: str, date: str) -> pd.DataFrame | None:
    """取 date 之前最近一次数据作为 diff 基线：优先全量快照文件，其次 history.csv。

    仅当 latest.json 已记录到 date 时，才允许用当天稍早的快照做基线（同日重跑）；
    否则当天快照可能来自一次失败的运行，必须严格用 date 之前的数据，避免和自己比。
    """
    latest = store.load_latest(ROOT, slug)
    processed_today = (latest or {}).get("date") == date
    d = store.comp_dir(ROOT, slug)
    snap = d / "snapshot"
    if snap.exists():
        cand = sorted((p.stem for p in snap.glob("*.csv")), reverse=True)
        cand = [c for c in cand if (c <= date if processed_today else c < date)]
        if cand:
            return pd.read_csv(
                snap / f"{cand[0]}.csv", dtype={"rank": "Int64", "team_id": str, "team": str, "score": float}
            )
    hist = store.load_history(ROOT, slug)
    if hist.empty:
        return None
    older = sorted(set(hist["date"]) - {""})
    older = [x for x in older if x < date]
    if not older:
        return None
    return hist[hist["date"] == older[-1]].copy()


def _process_stream(
    slug: str,
    name: str,
    lb_by_date: dict[str, pd.DataFrame],
    settings: config.Settings,
    deadline: str | None = None,
    category: str | None = None,
    awards_points: bool | None = None,
    user_rank: int | None = None,
) -> None:
    """对一场比赛按日期序列走完：快照 → history → diff 报告 → latest.json → 卡片。"""
    latest_prev = store.load_latest(ROOT, slug)
    known_ids = [str(t.get("team_id")) for t in (latest_prev or {}).get("tracked", []) if t.get("team_id")]
    name_overrides = overrides.load_overrides(ROOT)
    # 元数据缺失时沿用上一次 latest.json，避免回填/手动运行把结束日期清空
    deadline = deadline or (latest_prev or {}).get("deadline")
    category = category or (latest_prev or {}).get("category")
    if awards_points is None:
        awards_points = (latest_prev or {}).get("has_medals")
    if user_rank is None:
        user_rank = (latest_prev or {}).get("user_rank")

    reports: list[str] = []
    prev: pd.DataFrame | None = None
    for date in sorted(lb_by_date):
        lb = overrides.apply_overrides(lb_by_date[date], name_overrides)
        if prev is None:
            prev = _load_prev(slug, date)  # 先取基线（可能是昨天，也可能是今天上一次运行），再覆盖写今日快照
            if prev is not None:
                prev = overrides.apply_overrides(prev, name_overrides)
        store.save_snapshot(ROOT, slug, date, lb)
        chg = diff.compute_change(lb, prev, settings.teams, known_ids, user_rank=user_rank)
        if chg["tracked"]:
            known_ids = [t["team_id"] for t in chg["tracked"]]
        store.upsert_history(ROOT, slug, date, lb, settings.history_top, known_ids or [])

        if prev is not None:
            reports.append(diff.format_report(name, date, chg))
        else:
            reports.append(f"【{name} · {date}】开始记录（首次快照，追踪 {len(chg['tracked'])} 支队伍）")
        prev = lb

        store.save_latest(
            ROOT,
            slug,
            {
                "date": date,
                "slug": slug,
                "name": name,
                "total": chg["total"],
                "tracked": chg["tracked"],
                "top1_changed": chg["top1_changed"],
                "deadline": deadline,
                "category": category,
                "has_medals": awards_points,
                "user_rank": user_rank,
            },
        )
        prev = lb

    store.prune_snapshots(ROOT, slug, settings.keep_snapshots)

    latest = store.load_latest(ROOT, slug)
    if not (latest or {}).get("tracked"):
        print(f"[card skip] {name}: 你的队伍暂未出现在 Public LB（还没有有效提交/出分？），上榜后出卡")
    else:
        ids = {str(t.get("team_id")) for t in latest.get("tracked", [])}
        hist = store.load_history(ROOT, slug)
        rows = [
            {"date": r["date"], "rank": int(r["rank"]), "score": float(r["score"])}
            for _, r in hist[hist["team_id"].astype(str).isin(ids)].sort_values("date").iterrows()
        ]
        svgcard.render_card(name, latest, rows, store.comp_dir(ROOT, slug) / "card.svg")

    print("\n".join(reports))


def _merge_discovered(
    settings: config.Settings,
    entered: list[dict] | None = None,
) -> list[config.Competition]:
    """手动 competitions + 自动发现「我已加入的比赛」（去重、剔除黑名单、只留奖牌赛）。"""
    comps = list(settings.competitions)
    meta = {e["slug"]: e for e in (entered or []) if e.get("slug")}

    # 给手动配置的比赛补上结束日期/奖牌标记；有元数据且明确无奖牌时剔除
    manual: list[config.Competition] = []
    for comp in comps:
        m = meta.get(comp.slug)
        if m:
            comp.deadline = m.get("deadline_date")
            comp.category = m.get("category")
            comp.awards_points = m.get("awards_points")
            comp.user_rank = m.get("user_rank")
        if settings.medals_only and m is not None and m.get("awards_points") is not True:
            print(f"[SKIP] {comp.name}: 非奖牌赛（awards_points=False）")
            continue
        manual.append(comp)
    comps = manual

    if settings.discover == "off":
        return comps
    if entered is None:
        # 元数据/自动发现失败：不拦整套运行，退回手动列表
        return comps

    known = {c.slug for c in comps}
    excluded = set(settings.exclude)
    now = datetime.now()
    added = 0
    skipped_nonmedal = 0
    skipped_ended = 0
    for it in entered:
        slug = it["slug"]
        if slug in known or slug in excluded:
            continue
        if settings.medals_only and it.get("awards_points") is not True:
            skipped_nonmedal += 1
            continue
        dl = it.get("deadline")
        if isinstance(dl, str):
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    dl = datetime.strptime(dl, fmt)
                    break
                except ValueError:
                    dl = None
        if settings.discover == "active" and isinstance(dl, datetime):
            if dl.tzinfo is not None:
                dl = dl.replace(tzinfo=None)
            if dl < now:  # 已截止
                skipped_ended += 1
                continue
        comps.append(
            config.Competition(
                slug=slug,
                name=it["title"],
                deadline=it.get("deadline_date"),
                category=it.get("category"),
                awards_points=it.get("awards_points"),
                user_rank=it.get("user_rank"),
            )
        )
        added += 1
    print(
        f"自动发现：已加入 {len(entered)} 场，本轮新增追盯 {added} 场"
        f"（剔除无奖牌 {skipped_nonmedal} 场、已截止 {skipped_ended} 场、重复/黑名单若干）"
    )
    return comps


def _already_processed_today(slug: str) -> bool:
    """当天是否已经成功处理过（以 latest.json 的 date 为准，而不是 snapshot 文件）。"""
    latest = store.load_latest(ROOT, slug)
    return bool(latest and latest.get("date") == store.utc_today())


def cmd_run(settings: config.Settings) -> int:
    if not settings.competitions and settings.discover == "off":
        print("⚠️ config.yaml 尚未配置 competitions（示例见 config.example.yaml）。本次跳过抓取，保持绿灯。")
        return 0

    entered: list[dict] | None = None
    try:
        entered = fetch.list_entered_competitions()
        store.save_competitions(ROOT, entered)
    except Exception as e:
        print(f"⚠️ 读取比赛元数据失败（{e}），结束日期和奖牌过滤可能不完整", file=sys.stderr)

    comps = _merge_discovered(settings, entered)
    if not comps:
        print("没有可追盯的比赛（可能都无奖牌/已截止，或你还没 join 任何比赛）。本次跳过，保持绿灯。")
        return 0

    # 定时任务：按比赛逐个检查今天是否已成功更新；手动触发不设置该环境变量，总是全量抓。
    skip_processed = os.environ.get("LBWATCH_SKIP_EXISTING") == "1"
    failures: list[tuple[str, Exception]] = []
    skipped = 0
    for i, comp in enumerate(comps):
        if i:
            time.sleep(2.5)  # 场次间隔，降低 API 突发压力
        if skip_processed and _already_processed_today(comp.slug):
            print(f"[SKIP] {comp.name}: 今天已成功更新")
            skipped += 1
            continue
        try:
            lb = fetch.fetch_leaderboard(comp.slug)
            _process_stream(
                comp.slug,
                comp.name,
                {store.utc_today(): lb},
                settings,
                comp.deadline,
                comp.category,
                comp.awards_points,
                comp.user_rank,
            )
            print(f"[OK] {comp.name}")
        except fetch.EmptyLeaderboardError as e:
            # 还没有公开 LB：不算失败，也不影响其他比赛
            skipped += 1
            print(f"[SKIP] {comp.name}: {e}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 —— 单场失败不影响其他场次
            failures.append((comp.slug, e))
            print(f"[FAIL] {comp.name}: {e}", file=sys.stderr)

    attempted = len(comps) - skipped
    if failures and attempted > 0 and len(failures) == attempted:
        print("所有可抓取的比赛均失败。", file=sys.stderr)
        return 1

    _text, n = readme.render(ROOT, ROOT / "README.md")
    print(f"[OK] README 全景已更新（{n} 场比赛）")
    return 0


def cmd_demo(settings: config.Settings) -> int:
    comp = config.Competition(slug="demo-comp", name="Demo Competition")
    lb_by_date = demo.generate_snapshots(n_teams=800)
    demo_settings = config.Settings(
        teams=settings.teams + ([demo.TRACKED_NAME] if demo.TRACKED_NAME not in settings.teams else []),
        competitions=[comp],
        history_top=200,
        keep_snapshots=0,
    )
    _process_stream(comp.slug, comp.name, lb_by_date, demo_settings)
    print("[OK] demo 数据已生成（60 天合成快照，队伍「我的队伍」已自动追踪）")
    return 0


def cmd_card(settings: config.Settings) -> int:
    comps = list(settings.competitions)
    meta = store.load_competitions(ROOT)
    # 无网络降级：直接扫描 data/ 下所有已有数据的比赛（含 config 没写的）
    data_dir = ROOT / "data"
    if data_dir.exists():
        known = {c.slug for c in comps}
        for d in sorted(data_dir.iterdir()):
            if d.is_dir() and (d / "latest.json").exists() and d.name not in known:
                comps.append(config.Competition(slug=d.name, name=(store.load_latest(ROOT, d.name) or {}).get("name") or d.name))
    for comp in comps:
        m = meta.get(comp.slug)
        if settings.medals_only and m is not None and m.get("awards_points") is not True:
            print(f"[SKIP] {comp.slug}: 非奖牌赛")
            continue
        latest = store.load_latest(ROOT, comp.slug)
        if not latest:
            print(f"[SKIP] {comp.slug}: 无 latest.json（先跑 run/demo）")
            continue
        if not latest.get("tracked"):
            print(f"[SKIP] {comp.slug}: 你的队伍暂未上榜，无卡片")
            continue
        ids = {str(t.get("team_id")) for t in latest.get("tracked", [])}
        hist = store.load_history(ROOT, comp.slug)
        rows = [
            {"date": r["date"], "rank": int(r["rank"]), "score": float(r["score"])}
            for _, r in hist[hist["team_id"].astype(str).isin(ids)].sort_values("date").iterrows()
        ]
        svgcard.render_card(comp.name, latest, rows, store.comp_dir(ROOT, comp.slug) / "card.svg")
        print(f"[OK] 卡片已更新: data/{comp.slug}/card.svg")
    _text, n = readme.render(ROOT, ROOT / "README.md")
    print(f"[OK] README 全景已更新（{n} 场比赛）")
    return 0


def cmd_backfill(settings: config.Settings, args: list[str]) -> int:
    """用仓库里已有的 snapshot 回填 history/latest/卡片。

    用法: python -m lbwatch backfill <slug>:<YYYY-MM-DD[,YYYY-MM-DD...]>
    例:   python -m lbwatch backfill name-that-llm:2026-12-08,2026-12-09
    """
    if not args:
        print("用法: python -m lbwatch backfill <slug>:<YYYY-MM-DD[,YYYY-MM-DD...]>", file=sys.stderr)
        return 2
    spec = args[0].strip()
    if ":" in spec:
        slug, dates_str = spec.split(":", 1)
    elif len(args) >= 2:
        slug, dates_str = spec, args[1]
    else:
        print("缺少年份日期。用法: python -m lbwatch backfill <slug>:<dates>", file=sys.stderr)
        return 2

    slug = slug.strip()
    dates = [d.strip() for d in dates_str.split(",") if d.strip()]
    if not slug or not dates:
        print("slug 或日期为空。", file=sys.stderr)
        return 2

    snap_dir = store.comp_dir(ROOT, slug) / "snapshot"
    lb_by_date: dict[str, pd.DataFrame] = {}
    for date in dates:
        p = snap_dir / f"{date}.csv"
        if not p.exists():
            print(f"[SKIP] 快照不存在: {p}", file=sys.stderr)
            continue
        lb_by_date[date] = pd.read_csv(
            p, dtype={"rank": "Int64", "team_id": str, "team": str, "score": float}
        )
    if not lb_by_date:
        print("没有可回填的快照。", file=sys.stderr)
        return 1

    meta = store.load_competitions(ROOT).get(slug, {})
    name = meta.get("title") or slug
    for comp in settings.competitions:
        if comp.slug == slug:
            name = comp.name or name
            break
    else:
        latest = store.load_latest(ROOT, slug)
        if latest and latest.get("name"):
            name = latest["name"]
        elif meta.get("title"):
            name = meta["title"]

    _process_stream(
        slug,
        name,
        lb_by_date,
        settings,
        meta.get("deadline"),
        meta.get("category"),
        meta.get("awards_points"),
        meta.get("user_rank"),
    )
    _text, n = readme.render(ROOT, ROOT / "README.md")
    print(f"[OK] 回填完成: {slug} {', '.join(sorted(lb_by_date))}；README 更新（{n} 场比赛）")
    return 0


def cmd_correct_team(settings: config.Settings, args: list[str]) -> int:
    """按 team_id 精确更正历史队名（不删行）。

    用法:
      python -m lbwatch correct-team --team-id 123456 --name "New Name"
      python -m lbwatch correct-team --team-id 123456,789012 --redact
      python -m lbwatch correct-team --team-id 123456 --name "New Name" --dry-run
    """
    parser = argparse.ArgumentParser(prog="lbwatch correct-team")
    parser.add_argument("--team-id", action="append", required=True, help="team_id，可重复或逗号分隔")
    parser.add_argument("--name", default="", help="新的显示名（rename 时必填）")
    parser.add_argument("--redact", action="store_true", help="改为 Redacted，而不是指定名字")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写文件")
    ns = parser.parse_args(args)

    ids: list[str] = []
    for raw in ns.team_id:
        ids.extend(x.strip() for x in str(raw).split(",") if x.strip())
    ids = sorted(set(ids))
    if not ids:
        print("team_id 不能为空。", file=sys.stderr)
        return 2

    action = "redact" if ns.redact else "rename"
    if action == "rename" and not ns.name.strip():
        print("rename 需要 --name；如果要匿名化请用 --redact。", file=sys.stderr)
        return 2

    try:
        stats = overrides.correct_team(ROOT, ids, ns.name, action=action, dry_run=ns.dry_run)
    except ValueError as e:
        print(f"参数错误：{e}", file=sys.stderr)
        return 2

    prefix = "[DRY-RUN] " if stats.get("dry_run") else ""
    print(
        f"{prefix}已处理 {stats['overrides']} 个 team_id -> {stats['name']} ({stats['action']})；"
        f"改动 {stats['files']} 个文件 / {stats['rows']} 行。"
    )
    if not stats.get("dry_run"):
        print("提示：当前分支文件已更正；旧 Git 提交/第三方 clone 可能仍保留旧名，详见 PRIVACY.md。")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "run"

    try:
        settings = config.load()
    except FileNotFoundError:
        if cmd == "demo":
            # 没有配置文件也允许 demo 跑起来
            settings = config.Settings(teams=[demo.TRACKED_NAME], competitions=[config.Competition("demo-comp", "Demo")])
        elif cmd == "card":
            settings = config.Settings()  # 空配置：card 会扫描 data/ 下所有比赛
        else:
            raise

    if cmd == "run":
        return cmd_run(settings)
    if cmd == "demo":
        return cmd_demo(settings)
    if cmd == "card":
        return cmd_card(settings)
    if cmd == "backfill":
        return cmd_backfill(settings, argv[1:])
    if cmd == "correct-team":
        return cmd_correct_team(settings, argv[1:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
