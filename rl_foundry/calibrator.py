"""Sandboxed Agent Pass@k Calibration Gate & SFT Trajectory Harvester.

Measures real agent solve rate across `k` isolated trials without ever exposing
`tests/` or `solution/` to the agent workspace, then replays each trial's `/app`
state inside a `--network none` verifier container to score `/logs/verifier/reward.txt`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import CALIBRATIONS_DIR, STATE_DIR, ensure_dirs
from .db import connect_db
from .verifier import compute_task_sha256, container_engine, safe_image_tag


@dataclass
class TrialOutcome:
    trial: int
    reward: float
    duration_sec: float
    diff_lines: int
    agent_exit_code: int


@dataclass
class CalibrationReport:
    task_id: str
    sha256: str
    agent_name: str
    attempts: int
    solved: int
    pass_rate: float
    band: str
    trials: list[TrialOutcome]


def classify_band(pass_rate: float) -> str:
    if pass_rate > 0.75:
        return "TOO_EASY"
    if pass_rate > 0.0:
        return "GOLD_RL_ZONE"
    return "FRONTIER_HARD"


_QUOTA_OR_AUTH_PATTERNS = (
    "usage limit",
    "failed to authenticate",
    "model unavailable:",
)


def _has_quota_or_auth_error(trace: str) -> bool:
    lowered = trace.lower()
    return any(pat in lowered for pat in _QUOTA_OR_AUTH_PATTERNS)


def _decode_stream(data: str | bytes | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _ensure_valid_agent_trials(
    agent_name: str,
    trials: list[TrialOutcome],
    trial_traces: list[str],
    out_task_dir: Path,
) -> None:
    if agent_name in ("nop", "oracle") or not trials:
        return
    all_failed_without_edits = all(
        t.agent_exit_code not in (0, 124) and t.diff_lines == 0 for t in trials
    )
    any_quota_or_auth_error = any(
        t.diff_lines == 0 and _has_quota_or_auth_error(trace)
        for t, trace in zip(trials, trial_traces)
    )
    if all_failed_without_edits or any_quota_or_auth_error:
        raise RuntimeError(
            f"Agent '{agent_name}' failed before making edits (quota/auth error). Check logs in {out_task_dir}"
        )


def _strip_canary_header(text: str) -> str:
    lines = text.splitlines()
    while lines and "canary" in lines[0].lower():
        lines.pop(0)
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines)


def _resolve_agent_bin(binary: str, *fallback_rel_paths: str) -> str:
    found = shutil.which(binary)
    if found:
        return found
    home = Path.home()
    for rel in fallback_rel_paths:
        candidate = home / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return binary


def _build_agent_cmd(agent_name: str, prompt_file: Path, model: str | None) -> list[str]:
    prompt_text = prompt_file.read_text(encoding="utf-8")
    if agent_name == "codex":
        cmd = [
            _resolve_agent_bin("codex", ".local/bin/codex"),
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
        ]
        if model:
            cmd.extend(["-m", model])
        cmd.append(prompt_text)
        return cmd
    if agent_name == "claude":
        cmd = [
            _resolve_agent_bin("claude", ".local/bin/claude"),
            "-p",
            "--dangerously-skip-permissions",
        ]
        if model:
            cmd.extend(["--model", model])
        cmd.append(prompt_text)
        return cmd
    if agent_name == "opencode":
        cmd = [
            _resolve_agent_bin("opencode", ".local/bin/opencode", ".bun/bin/opencode"),
            "run",
            "--auto",
            "--archived",
        ]
        if model:
            cmd.extend(["-m", model])
        cmd.append(prompt_text)
        return cmd
    raise ValueError(f"Unsupported external agent '{agent_name}' (expected: nop, oracle, codex, claude, opencode)")


def calibrate_task(
    task_dir: str | Path,
    agent_name: str = "codex",
    attempts: int = 4,
    model: str | None = None,
    timeout_sec: int = 420,
    cleanup_image: bool = True,
    db_path: Path | None = None,
) -> CalibrationReport:
    ensure_dirs()
    tdir = Path(task_dir).resolve()
    task_id = tdir.name
    digest = compute_task_sha256(tdir)
    engine = container_engine()
    img_tag = safe_image_tag(f"{task_id}-cal")

    out_task_dir = CALIBRATIONS_DIR / task_id
    out_task_dir.mkdir(parents=True, exist_ok=True)
    trials_scratch = STATE_DIR / "trials"
    trials_scratch.mkdir(parents=True, exist_ok=True)

    clean_prompt = _strip_canary_header((tdir / "instruction.md").read_text(encoding="utf-8"))

    subprocess.run(
        [engine, "build", "-f", str(tdir / "environment" / "Dockerfile"), "-t", img_tag, str(tdir / "environment")],
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    )

    trials: list[TrialOutcome] = []
    trial_traces: list[str] = []

    try:
        for idx in range(1, attempts + 1):
            t0 = time.monotonic()
            with tempfile.TemporaryDirectory(prefix=f"rlf-cal-{idx}-", dir=str(trials_scratch)) as tmp_str:
                tmp = Path(tmp_str)
                work_app = tmp / "app"
                work_app.mkdir()
                logs_dir = tmp / "logs"
                logs_dir.mkdir()
                agent_trace = ""

                if agent_name == "nop":
                    agent_rc = 0
                    diff_lines = 0
                    subprocess.run(
                        [
                            engine, "run", "--rm", "--network", "none",
                            "-v", f"{tdir / 'tests'}:/tests:ro,Z",
                            "-v", f"{logs_dir}:/logs/verifier:rw,Z",
                            img_tag, "bash", "/tests/test.sh",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=180,
                    )
                elif agent_name == "oracle":
                    agent_rc = 0
                    diff_lines = len((tdir / "solution" / "solve.sh").read_text().splitlines())
                    subprocess.run(
                        [
                            engine, "run", "--rm", "--network", "none",
                            "-v", f"{tdir / 'solution'}:/solution:ro,Z",
                            "-v", f"{tdir / 'tests'}:/tests:ro,Z",
                            "-v", f"{logs_dir}:/logs/verifier:rw,Z",
                            img_tag, "bash", "-lc", "bash /solution/solve.sh && bash /tests/test.sh",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=240,
                    )
                else:
                    # Extract ONLY /app from clean image into isolated host workspace (no /tests, no /solution!)
                    cid = subprocess.check_output([engine, "create", img_tag], text=True).strip()
                    try:
                        subprocess.run([engine, "cp", f"{cid}:/app/.", str(work_app)], check=True, capture_output=True)
                    finally:
                        subprocess.run([engine, "rm", "-f", cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

                    subprocess.run(["git", "-C", str(work_app), "init", "-q"], check=True)
                    subprocess.run(["git", "-C", str(work_app), "add", "-A"], check=True)
                    subprocess.run(
                        ["git", "-C", str(work_app), "-c", "user.name=cal", "-c", "user.email=cal@local", "commit", "-q", "-m", "base"],
                        check=True,
                    )

                    prompt_file = tmp / "PROMPT.md"
                    prompt_file.write_text(
                        "You are working inside the repository root (corresponding to `/app` in the target container).\n"
                        "Modify the files in the current directory to satisfy every requirement below.\n\n"
                        + clean_prompt,
                        encoding="utf-8",
                    )
                    cmd = _build_agent_cmd(agent_name, prompt_file, model)
                    try:
                        aproc = subprocess.run(
                            cmd,
                            cwd=str(work_app),
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            text=True,
                            timeout=timeout_sec,
                        )
                        agent_rc = aproc.returncode
                        agent_trace = aproc.stdout + "\n" + aproc.stderr
                    except subprocess.TimeoutExpired as tex:
                        agent_rc = 124
                        agent_trace = _decode_stream(tex.stdout) + "\n" + _decode_stream(tex.stderr) + "\n[TIMEOUT]"

                    diff_text = subprocess.check_output(
                        [
                            "git",
                            "-C",
                            str(work_app),
                            "diff",
                            "--",
                            ".",
                            ":(exclude)bin/**",
                            ":(exclude)obj/**",
                            ":(exclude)**/bin/**",
                            ":(exclude)**/obj/**",
                        ],
                        text=True,
                    )
                    diff_lines = len([ln for ln in diff_text.splitlines() if ln.startswith(("+", "-"))])
                    shutil.rmtree(work_app / ".git", ignore_errors=True)

                    # Save agent patch & trace before verification / quota check
                    (out_task_dir / f"trial-{idx}-{agent_name}.patch").write_text(diff_text, encoding="utf-8")
                    (out_task_dir / f"trial-{idx}-{agent_name}.log").write_text(agent_trace[-20000:], encoding="utf-8")

                    if diff_lines == 0 and _has_quota_or_auth_error(agent_trace):
                        raise RuntimeError(
                            f"Agent '{agent_name}' failed before making edits (quota/auth error). Check logs in {out_task_dir}"
                        )

                    # Replay modified /app inside an offline `--network none` verifier container!
                    subprocess.run(
                        [
                            engine, "run", "--rm", "--network", "none",
                            "-v", f"{work_app}:/app:rw,Z",
                            "-v", f"{tdir / 'tests'}:/tests:ro,Z",
                            "-v", f"{logs_dir}:/logs/verifier:rw,Z",
                            img_tag,
                            "sh", "-c", "if command -v bash >/dev/null 2>&1; then exec bash /tests/test.sh; else exec sh /tests/test.sh; fi",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=240,
                    )

                rfile = logs_dir / "reward.txt"
                reward = float(rfile.read_text().strip()) if rfile.is_file() else 0.0
                dt = round(time.monotonic() - t0, 2)
                trials.append(
                    TrialOutcome(
                        trial=idx,
                        reward=reward,
                        duration_sec=dt,
                        diff_lines=diff_lines,
                        agent_exit_code=agent_rc,
                    )
                )
                trial_traces.append(agent_trace)
    finally:
        if cleanup_image:
            subprocess.run([engine, "rmi", "-f", img_tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    _ensure_valid_agent_trials(agent_name, trials, trial_traces, out_task_dir)

    solved = sum(1 for t in trials if t.reward >= 1.0)
    pass_rate = round(solved / attempts, 4) if attempts > 0 else 0.0
    band = classify_band(pass_rate)

    report = CalibrationReport(
        task_id=task_id,
        sha256=digest,
        agent_name=agent_name if not model else f"{agent_name}:{model}",
        attempts=attempts,
        solved=solved,
        pass_rate=pass_rate,
        band=band,
        trials=trials,
    )
    (out_task_dir / "summary.json").write_text(json.dumps(asdict(report), indent=2) + "\n", encoding="utf-8")

    conn = connect_db(db_path)
    with conn:
        conn.execute(
            """
            INSERT INTO calibrations (task_id, sha256, agent_name, attempts, solved, pass_rate, band, details_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.task_id,
                report.sha256,
                report.agent_name,
                report.attempts,
                report.solved,
                report.pass_rate,
                report.band,
                json.dumps(asdict(report)),
            ),
        )
    conn.close()
    return report
