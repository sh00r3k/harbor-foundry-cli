"""Console-script entrypoint for ``harbor-foundry`` and ``rlf`` (Harbor 0.20+ / schema 1.3)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .calibrator import calibrate_task
from .db import connect_db
from .dossier import build_worker_dossier
from .linter import lint_task
from .miner import mine_repository
from .packager import pack_batch
from .recipes import extract_recipe_from_commit
from .verifier import verify_task_offline


def cmd_mine(args: argparse.Namespace) -> int:
    rc = 0
    for r in args.repos:
        try:
            cands = mine_repository(
                r,
                limit=args.limit,
                min_code_files=args.min_code_files,
                include_untested_fixes=not args.tests_only,
                allow_donor=args.allow_donor,
            )
        except PermissionError as exc:
            print(f"[BLOCKED] {exc}", file=sys.stderr)
            rc = 2 if args.strict else rc
            continue
        print(f"\n=== {Path(r).name}: {len(cands)} candidates persisted (showing top {args.top}) ===")
        for c in cands[: args.top]:
            print(
                f"  [{c.score:3d}] {c.sha} | {c.commit_date} | {c.category:19s} "
                f"| code={len(c.code_files):2d} tests={len(c.test_files):2d} "
                f"(+{c.insertions}/-{c.deletions}) | {c.subject[:65]}"
            )
    return rc


def cmd_extract_recipe(args: argparse.Namespace) -> int:
    out = extract_recipe_from_commit(
        repo_path=args.repo,
        sha=args.sha,
        recipe_id=args.recipe_id,
        difficulty=args.difficulty,
    )
    print(f"[OK] Extracted sanitized code-free recipe -> {out}")
    return 0


def cmd_dossier(args: argparse.Namespace) -> int:
    rec, b_dotnet, b_poly = build_worker_dossier(
        repo_path=args.repo,
        sha=args.sha,
        recipe_id=args.recipe_id,
        difficulty=args.difficulty,
        allow_donor=args.allow_donor,
    )
    print(f"[OK] Recipe JSON       -> {rec}")
    print(f"[OK] .NET 10 Brief     -> {b_dotnet}")
    print(f"[OK] Polyglot Brief    -> {b_poly}")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    extra = [x.strip() for x in args.forbid.split(",") if x.strip()]
    rep = lint_task(args.task_dir, extra_forbidden=extra, allow_minimal=args.allow_minimal)
    if not rep.passed:
        print(f"[FAIL] {rep.task_dir} ({rep.code_files} code files, {rep.code_loc} LOC):", file=sys.stderr)
        for e in rep.errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(
        f"[PASS] {rep.task_dir}: all 12 Harbor 1.3 / NDA / STCG gates passed "
        f"({rep.code_files} files, {rep.code_loc} LOC)."
    )
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    extra = [x.strip() for x in args.forbid.split(",") if x.strip()]
    res = verify_task_offline(
        args.task_dir,
        oracle_runs=args.runs,
        allow_minimal=args.allow_minimal,
        extra_forbidden=extra,
        cleanup_image=not args.keep_image,
    )
    if not res.passed:
        print(f"[FAIL] {res.task_id}: {res.error}", file=sys.stderr)
        return 1
    print(
        f"[PASS] {res.task_id} | sha256={res.sha256[:12]} | {res.code_files} files ({res.code_loc} LOC) "
        f"| NOP_reward={res.nop_reward:.1f} | {res.oracle_runs}x offline Oracle reward=1.0 (avg={res.avg_oracle_sec:.2f}s)"
    )
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    rep = calibrate_task(
        args.task_dir,
        agent_name=args.agent,
        attempts=args.attempts,
        model=args.model,
        timeout_sec=args.timeout,
    )
    pct = int(round(rep.pass_rate * 100))
    print(
        f"[CALIBRATED] {rep.task_id} | agent={rep.agent_name} "
        f"| solved={rep.solved}/{rep.attempts} ({pct}%) | band={rep.band}"
    )
    for t in rep.trials:
        print(
            f"  trial {t.trial}: reward={t.reward:.1f} "
            f"| diff_lines={t.diff_lines} | duration={t.duration_sec:.2f}s"
        )
    return 0


def cmd_pack(args: argparse.Namespace) -> int:
    out = pack_batch(args.batch_id, args.tasks, org=args.org)
    print(f"[OK] Packed official Harbor 1.3 dataset -> {out}")
    print(f"     Manifest:  {out / 'dataset.toml'}")
    print(f"     Datasheet: {out / 'DATASHEET.md'}")
    print(f"     Archive:   {out.parent / (args.batch_id + '.tar.gz')}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    conn = connect_db()
    c_cnt = conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]
    r_cnt = conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0]
    v_cnt = conn.execute("SELECT COUNT(DISTINCT task_id) FROM verifications WHERE passed = 1").fetchone()[0]
    cal_cnt = conn.execute("SELECT COUNT(DISTINCT task_id) FROM calibrations").fetchone()[0]
    b_cnt = conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
    print(
        f"rl-foundry funnel: candidates={c_cnt} | recipes={r_cnt} | verified_tasks={v_cnt} "
        f"| calibrated_tasks={cal_cnt} | batches={b_cnt}"
    )
    conn.close()
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    conn = connect_db()
    sql = """
        SELECT c.repo_name, c.sha, c.commit_date, c.category, c.score, c.insertions, c.deletions, c.subject
        FROM candidates c
        LEFT JOIN recipes r ON r.source_sha = c.sha
        WHERE r.recipe_id IS NULL
    """
    params: list[object] = []
    if args.repo:
        sql += " AND c.repo_name = ?"
        params.append(args.repo)
    sql += " ORDER BY c.score DESC, (c.insertions + c.deletions) DESC LIMIT ?"
    params.append(args.limit)
    rows = conn.execute(sql, params).fetchall()
    print(f"Next {len(rows)} unprocessed top candidates:")
    for r in rows:
        print(
            f"  [{r['score']:3d}] {r['repo_name']}@{r['sha']} | {r['commit_date']} | {r['category']:19s} "
            f"| +{r['insertions']}/-{r['deletions']} | {r['subject'][:64]}"
        )
    conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="harbor-foundry",
        description="Harbor Foundry closed-loop CLI (Harbor 0.20+ / schema 1.3)",
    )
    p.add_argument("--version", action="version", version=f"harbor-foundry {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mine", help="Mine candidate bugfix commits from repositories")
    m.add_argument("repos", nargs="+")
    m.add_argument("--limit", type=int, default=5000)
    m.add_argument("--top", type=int, default=10)
    m.add_argument("--min-code-files", type=int, default=2)
    m.add_argument("--tests-only", action="store_true")
    m.add_argument("--allow-donor", action="store_true")
    m.add_argument("--strict", action="store_true")
    m.set_defaults(func=cmd_mine)

    er = sub.add_parser("extract-recipe", help="Extract code-free sanitized bug recipe from commit")
    er.add_argument("repo")
    er.add_argument("sha")
    er.add_argument("--id", dest="recipe_id", required=True)
    er.add_argument("--difficulty", default="hard")
    er.set_defaults(func=cmd_extract_recipe)

    ds = sub.add_parser("dossier", help="Analyze donor diff and generate sanitized dual-track Worker Briefs")
    ds.add_argument("repo")
    ds.add_argument("sha")
    ds.add_argument("--id", dest="recipe_id", required=True)
    ds.add_argument("--difficulty", default="hard")
    ds.add_argument("--allow-donor", action="store_true")
    ds.set_defaults(func=cmd_dossier)

    ln = sub.add_parser("lint", help="Run 12-gate Harbor 1.3, Native SDK, STCG, Anti-Hint, and NDA/secret linter")
    ln.add_argument("task_dir")
    ln.add_argument("--forbid", default="")
    ln.add_argument("--allow-minimal", action="store_true")
    ln.set_defaults(func=cmd_lint)

    vf = sub.add_parser("verify", help="Run 3-phase offline Podman/Docker verification (/logs/verifier/reward.txt)")
    vf.add_argument("task_dir")
    vf.add_argument("--runs", type=int, default=3)
    vf.add_argument("--forbid", default="")
    vf.add_argument("--allow-minimal", action="store_true")
    vf.add_argument("--keep-image", action="store_true")
    vf.set_defaults(func=cmd_verify)

    cb = sub.add_parser("calibrate", help="Run sandboxed Pass@k agent calibration and harvest SFT patches")
    cb.add_argument("task_dir")
    cb.add_argument("-a", "--agent", default="codex", choices=["nop", "oracle", "codex", "claude", "opencode"])
    cb.add_argument("-k", "--attempts", type=int, default=4)
    cb.add_argument("-m", "--model", default=None)
    cb.add_argument("--timeout", type=int, default=420)
    cb.set_defaults(func=cmd_calibrate)

    pk = sub.add_parser("pack", help="Export verified tasks into an official Harbor 1.3 dataset + tarball")
    pk.add_argument("batch_id")
    pk.add_argument("tasks", nargs="+")
    pk.add_argument("--org", default="rlfoundry")
    pk.set_defaults(func=cmd_pack)

    st = sub.add_parser("status", help="Show pipeline SQLite funnel status")
    st.set_defaults(func=cmd_status)

    qu = sub.add_parser("queue", help="List top-scored unprocessed candidate commits ready for dossier")
    qu.add_argument("--repo", default=None, help="Filter by repo_name (e.g. acme-billing)")
    qu.add_argument("-n", "--limit", type=int, default=15)
    qu.set_defaults(func=cmd_queue)

    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
