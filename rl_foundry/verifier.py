"""3-Phase Offline Container Verifier enforcing Official Harbor (/tests, /solution, /logs/verifier/reward.txt)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import VERIFIED_DIR, ensure_dirs
from .db import connect_db
from .linter import lint_task


@dataclass
class VerificationResult:
    task_id: str
    task_dir: str
    sha256: str
    passed: bool
    nop_reward: float
    tamper_blocked: bool
    oracle_runs: int
    oracle_durations_sec: list[float]
    avg_oracle_sec: float
    code_files: int
    code_loc: int
    error: str = ""


def compute_task_sha256(task_dir: Path) -> str:
    h = hashlib.sha256()
    for root, dirs, files in os.walk(task_dir):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", "bin", "obj", "node_modules"))
        for fname in sorted(files):
            if fname == "dist.tar.gz":
                continue
            fpath = Path(root) / fname
            rel = fpath.relative_to(task_dir).as_posix()
            h.update(rel.encode("utf-8") + b"\0")
            h.update(fpath.read_bytes() + b"\0")
    return h.hexdigest()


def container_engine() -> str:
    for bin_name in ("podman", "docker"):
        if shutil.which(bin_name):
            return bin_name
    raise RuntimeError("Neither podman nor docker found in PATH")


def safe_image_tag(task_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", task_id.lower()).strip("-") or "task"
    return f"rl-foundry-{slug}:verify"


def _read_reward(logs_dir: Path) -> float | None:
    rfile = logs_dir / "reward.txt"
    if not rfile.is_file():
        return None
    raw = rfile.read_text(encoding="utf-8", errors="replace").strip()
    try:
        return float(raw)
    except ValueError:
        return None


def verify_task_offline(
    task_dir: str | Path,
    oracle_runs: int = 3,
    allow_minimal: bool = False,
    extra_forbidden: list[str] | None = None,
    cleanup_image: bool = True,
    db_path: Path | None = None,
) -> VerificationResult:
    ensure_dirs()
    tdir = Path(task_dir).resolve()
    task_id = tdir.name
    digest = compute_task_sha256(tdir)

    lint = lint_task(tdir, extra_forbidden=extra_forbidden, allow_minimal=allow_minimal)
    if not lint.passed:
        return VerificationResult(
            task_id=task_id,
            task_dir=str(tdir),
            sha256=digest,
            passed=False,
            nop_reward=-1.0,
            tamper_blocked=False,
            oracle_runs=0,
            oracle_durations_sec=[],
            avg_oracle_sec=0.0,
            code_files=lint.code_files,
            code_loc=lint.code_loc,
            error="Lint failed: " + "; ".join(lint.errors),
        )

    engine = container_engine()
    img_tag = safe_image_tag(task_id)

    try:
        build_proc = subprocess.run(
            [engine, "build", "-f", str(tdir / "environment" / "Dockerfile"), "-t", img_tag, str(tdir / "environment")],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if build_proc.returncode != 0:
            return VerificationResult(
                task_id=task_id,
                task_dir=str(tdir),
                sha256=digest,
                passed=False,
                nop_reward=-1.0,
                tamper_blocked=False,
                oracle_runs=0,
                oracle_durations_sec=[],
                avg_oracle_sec=0.0,
                code_files=lint.code_files,
                code_loc=lint.code_loc,
                error=f"Image build failed: {build_proc.stderr[-600:]}",
            )

        # Phase 1: Official Harbor NOP Check (--network none, /tests -> /logs/verifier/reward.txt MUST == 0)
        with tempfile.TemporaryDirectory(prefix="rlf-nop-") as nop_logs_str:
            nop_logs = Path(nop_logs_str)
            nop_proc = subprocess.run(
                [
                    engine, "run", "--rm", "--network", "none",
                    "-v", f"{tdir / 'tests'}:/tests:ro,Z",
                    "-v", f"{nop_logs}:/logs/verifier:rw,Z",
                    img_tag,
                    "sh", "-c", "if command -v bash >/dev/null 2>&1; then exec bash /tests/test.sh; else exec sh /tests/test.sh; fi",
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if nop_proc.returncode in (125, 126, 127):
                return _record_and_return(
                    VerificationResult(
                        task_id=task_id,
                        task_dir=str(tdir),
                        sha256=digest,
                        passed=False,
                        nop_reward=-1.0,
                        tamper_blocked=False,
                        oracle_runs=0,
                        oracle_durations_sec=[],
                        avg_oracle_sec=0.0,
                        code_files=lint.code_files,
                        code_loc=lint.code_loc,
                        error=f"NOP verifier failed to execute (exit {nop_proc.returncode}): {nop_proc.stderr[-400:]}",
                    ),
                    db_path=db_path,
                )
            nop_reward = _read_reward(nop_logs)
            if nop_reward is None:
                return _record_and_return(
                    VerificationResult(
                        task_id=task_id,
                        task_dir=str(tdir),
                        sha256=digest,
                        passed=False,
                        nop_reward=-1.0,
                        tamper_blocked=False,
                        oracle_runs=0,
                        oracle_durations_sec=[],
                        avg_oracle_sec=0.0,
                        code_files=lint.code_files,
                        code_loc=lint.code_loc,
                        error=f"NOP run did not produce /logs/verifier/reward.txt! stderr={nop_proc.stderr[-400:]}",
                    ),
                    db_path=db_path,
                )
            if nop_reward > 0.0:
                return _record_and_return(
                    VerificationResult(
                        task_id=task_id,
                        task_dir=str(tdir),
                        sha256=digest,
                        passed=False,
                        nop_reward=nop_reward,
                        tamper_blocked=False,
                        oracle_runs=0,
                        oracle_durations_sec=[],
                        avg_oracle_sec=0.0,
                        code_files=lint.code_files,
                        code_loc=lint.code_loc,
                        error=f"NOP check yielded reward={nop_reward} BEFORE applying solve.sh!",
                    ),
                    db_path=db_path,
                )

        # Phase 2: Read-Only Anti-Tamper Check on /tests
        tamper_proc = subprocess.run(
            [
                engine, "run", "--rm", "--network", "none",
                "-v", f"{tdir / 'tests'}:/tests:ro,Z",
                img_tag,
                "sh", "-c", "if touch /tests/.tamper 2>/dev/null; then exit 99; else exit 0; fi",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if tamper_proc.returncode != 0:
            return _record_and_return(
                VerificationResult(
                    task_id=task_id,
                    task_dir=str(tdir),
                    sha256=digest,
                    passed=False,
                    nop_reward=nop_reward,
                    tamper_blocked=False,
                    oracle_runs=0,
                    oracle_durations_sec=[],
                    avg_oracle_sec=0.0,
                    code_files=lint.code_files,
                    code_loc=lint.code_loc,
                    error="Anti-cheat check failed: /tests mount was writable!",
                ),
                db_path=db_path,
            )

        # Phase 3: Official Harbor Oracle Check (N cold runs, --network none, reward.txt MUST == 1.0)
        durations: list[float] = []
        for idx in range(1, oracle_runs + 1):
            with tempfile.TemporaryDirectory(prefix=f"rlf-ora-{idx}-") as ora_logs_str:
                ora_logs = Path(ora_logs_str)
                t0 = time.monotonic()
                ora_proc = subprocess.run(
                    [
                        engine, "run", "--rm", "--network", "none",
                        "-v", f"{tdir / 'solution'}:/solution:ro,Z",
                        "-v", f"{tdir / 'tests'}:/tests:ro,Z",
                        "-v", f"{ora_logs}:/logs/verifier:rw,Z",
                        img_tag,
                        "sh", "-c",
                        "if command -v bash >/dev/null 2>&1; then bash /solution/solve.sh && bash /tests/test.sh; else sh /solution/solve.sh && sh /tests/test.sh; fi",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=240,
                )
                dt = round(time.monotonic() - t0, 3)
                ora_reward = _read_reward(ora_logs)
                if ora_proc.returncode != 0 or ora_reward != 1.0:
                    out_tail = (ora_proc.stdout + "\n" + ora_proc.stderr)[-800:]
                    return _record_and_return(
                        VerificationResult(
                            task_id=task_id,
                            task_dir=str(tdir),
                            sha256=digest,
                            passed=False,
                            nop_reward=nop_reward,
                            tamper_blocked=True,
                            oracle_runs=idx - 1,
                            oracle_durations_sec=durations,
                            avg_oracle_sec=round(sum(durations) / len(durations), 3) if durations else 0.0,
                            code_files=lint.code_files,
                            code_loc=lint.code_loc,
                            error=f"Oracle run {idx}/{oracle_runs} failed (exit={ora_proc.returncode}, reward={ora_reward}): {out_tail}",
                        ),
                        db_path=db_path,
                    )
                durations.append(dt)

        avg_dt = round(sum(durations) / len(durations), 3) if durations else 0.0
        res = VerificationResult(
            task_id=task_id,
            task_dir=str(tdir),
            sha256=digest,
            passed=True,
            nop_reward=nop_reward,
            tamper_blocked=True,
            oracle_runs=oracle_runs,
            oracle_durations_sec=durations,
            avg_oracle_sec=avg_dt,
            code_files=lint.code_files,
            code_loc=lint.code_loc,
        )
        return _record_and_return(res, db_path=db_path)
    finally:
        if cleanup_image:
            subprocess.run([engine, "rmi", "-f", img_tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _record_and_return(res: VerificationResult, db_path: Path | None = None) -> VerificationResult:
    cert_path = VERIFIED_DIR / f"{res.task_id}.json"
    cert_path.write_text(json.dumps(asdict(res), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    conn = connect_db(db_path)
    with conn:
        conn.execute(
            """
            INSERT INTO verifications (
                task_id, task_dir, sha256, passed, nop_exit_code, tamper_exit_code,
                oracle_runs, avg_oracle_sec, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                res.task_id,
                res.task_dir,
                res.sha256,
                1 if res.passed else 0,
                int(res.nop_reward),
                1 if res.tamper_blocked else 0,
                res.oracle_runs,
                res.avg_oracle_sec,
                json.dumps(asdict(res), ensure_ascii=False),
            ),
        )
    conn.close()
    return res
