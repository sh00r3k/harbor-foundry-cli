"""Commercial Batch Exporter producing Official Harbor 0.20.0 dataset.toml + metric.py + tarballs."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tarfile
import tomllib
from datetime import datetime, timezone
from pathlib import Path

from .config import DIST_DIR, HARBOR_ORG_DEFAULT, HARBOR_UV_PYTHON, VERIFIED_DIR, ensure_dirs
from .db import connect_db
from .verifier import compute_task_sha256

METRIC_PY_SOURCE = """\
# /// script
# dependencies = []
# ///
import argparse
import json
from pathlib import Path


def main(input_path: Path, output_path: Path) -> None:
    rewards: list[float] = []
    for line in input_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        reward = json.loads(line)
        if reward is None:
            rewards.append(0.0)
        elif isinstance(reward, dict):
            rewards.extend(float(v) for v in reward.values())
        else:
            rewards.append(float(reward))
    mean = sum(rewards) / len(rewards) if rewards else 0.0
    output_path.write_text(json.dumps({"mean": round(mean, 6)}) + "\\n", encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("-i", "--input-path", type=Path, required=True)
    p.add_argument("-o", "--output-path", type=Path, required=True)
    a = p.parse_args()
    main(a.input_path, a.output_path)
"""


def _lookup_latest_calibration(conn, task_id: str, sha256: str) -> str:
    row = conn.execute(
        """
        SELECT agent_name, solved, attempts, pass_rate, band
        FROM calibrations
        WHERE task_id = ? AND sha256 = ? AND agent_name NOT IN ('nop', 'oracle')
        ORDER BY id DESC LIMIT 1
        """,
        (task_id, sha256),
    ).fetchone()
    if row is None:
        return "uncalibrated"
    pct = int(round(row["pass_rate"] * 100))
    return f"{row['solved']}/{row['attempts']} ({pct}% · {row['band']} · {row['agent_name']})"


def pack_batch(
    batch_id: str,
    task_dirs: list[str | Path],
    org: str = HARBOR_ORG_DEFAULT,
    dist_root: Path | None = None,
    verified_dir: Path | None = None,
    db_path: Path | None = None,
    validate_native_harbor: bool = True,
) -> Path:
    ensure_dirs()
    vdir = verified_dir or VERIFIED_DIR
    base_dist = dist_root or DIST_DIR
    out_root = base_dist / batch_id
    if out_root.exists():
        shutil.rmtree(out_root)
    tasks_out = out_root / "tasks"
    tasks_out.mkdir(parents=True, exist_ok=True)

    conn = connect_db(db_path)
    packed_items: list[dict] = []

    try:
        for raw_td in task_dirs:
            tdir = Path(raw_td).resolve()
            tid = tdir.name
            cert_file = vdir / f"{tid}.json"
            if not cert_file.is_file():
                raise ValueError(f"Task '{tid}' has no verification certificate. Run 'rlf verify' first.")
            cert = json.loads(cert_file.read_text(encoding="utf-8"))
            cur_sha = compute_task_sha256(tdir)
            if not cert.get("passed") or cert.get("sha256") != cur_sha:
                raise ValueError(
                    f"Task '{tid}' certificate is stale or failed (cert={str(cert.get('sha256'))[:10]}, current={cur_sha[:10]})."
                )

            cfg = tomllib.loads((tdir / "task.toml").read_text(encoding="utf-8"))
            t_pkg = cfg.get("task", {})
            t_meta = cfg.get("metadata", {})
            harbor_name = t_pkg.get("name") or f"{org}/{tid}"

            dest = tasks_out / tid
            shutil.copytree(
                tdir,
                dest,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "bin", "obj", "node_modules", "*.pyc", "dist.tar.gz"),
            )

            # Create per-task Harbor package archive inside tasks/<tid>.tar.gz
            task_tar = tasks_out / f"{tid}.tar.gz"
            with tarfile.open(task_tar, "w:gz") as tf:
                tf.add(dest, arcname=tid)

            cal_str = _lookup_latest_calibration(conn, tid, cur_sha)

            packed_items.append(
                {
                    "task_id": tid,
                    "harbor_name": harbor_name,
                    "category": t_meta.get("category", "software_engineering"),
                    "difficulty": t_meta.get("difficulty", "hard"),
                    "stack": t_meta.get("stack", "unspecified"),
                    "license": t_meta.get("license", "Proprietary-Clean"),
                    "code_files": cert.get("code_files", 0),
                    "code_loc": cert.get("code_loc", 0),
                    "oracle_runs": cert.get("oracle_runs", 0),
                    "avg_oracle_sec": cert.get("avg_oracle_sec", 0.0),
                    "calibration": cal_str,
                    "sha256": cur_sha,
                }
            )

        # Write official Harbor 0.20+ metric.py + dataset.toml
        metric_path = out_root / "metric.py"
        metric_path.write_text(METRIC_PY_SOURCE, encoding="utf-8")
        metric_digest = "sha256:" + hashlib.sha256(metric_path.read_bytes()).hexdigest()

        ds_name = batch_id if "/" in batch_id else f"{org}/{batch_id}"
        ds_lines = [
            f"# Official Harbor 0.20+ Dataset Manifest for {ds_name}",
            "",
            "[dataset]",
            f'name = "{ds_name}"',
            f'description = "Verified offline RLVR software engineering environments ({len(packed_items)} tasks)."',
            "authors = []",
            'keywords = ["rlvr", "coding", "concurrency", "security"]',
            "",
        ]
        for item in packed_items:
            ds_lines.extend(
                [
                    "[[tasks]]",
                    f'name = "{item["harbor_name"]}"',
                    f'digest = "sha256:{item["sha256"]}"',
                    "",
                ]
            )
        ds_lines.extend(
            [
                "[[files]]",
                'path = "metric.py"',
                f'digest = "{metric_digest}"',
                "",
            ]
        )
        dataset_toml_path = out_root / "dataset.toml"
        dataset_toml_path.write_text("\n".join(ds_lines), encoding="utf-8")

        if validate_native_harbor and HARBOR_UV_PYTHON.is_file():
            proc = subprocess.run(
                [
                    str(HARBOR_UV_PYTHON),
                    "-c",
                    "import sys, tomllib; from harbor.models.dataset.manifest import DatasetManifest; "
                    "DatasetManifest.model_validate(tomllib.loads(open(sys.argv[1]).read()))",
                    str(dataset_toml_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Generated dataset.toml failed Harbor DatasetManifest validation: {proc.stderr}")

        created_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        manifest = {
            "schema": "harbor-dataset-bundle/1.3",
            "dataset_name": ds_name,
            "batch_id": batch_id,
            "created_at": created_iso,
            "network_mode": "no-network",
            "reward_protocol": "/logs/verifier/reward.txt",
            "provenance": "100% clean-room / permissive license verified; zero third-party NDA or PII",
            "task_count": len(packed_items),
            "tasks": packed_items,
        }
        manifest_path = out_root / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        datasheet_lines = [
            f"# RL Environment Dataset Datasheet — `{ds_name}`",
            "",
            f"- **Generated:** {created_iso}",
            f"- **Standard:** Official Harbor 0.20+ (`schema_version = \"1.3\"`, `dataset.toml`, `/tests/test.sh` -> `/logs/verifier/reward.txt`)",
            f"- **Network Isolation:** Strict offline (`network_mode = \"no-network\"`, verified under `--network none`)",
            f"- **Verification Gates:** 12 static lint/STCG/Anti-Hint/NDA gates + NOP (`reward=0`) + read-only `/tests` tamper block + 3x cold Oracle (`reward=1`)",
            "- **Calibration Protocol:** Sandboxed `Pass@k` against frontier coding agent (`codex`) with zero access to `/tests` or `/solution` (`FRONTIER_HARD`: 0% frontier / 100% Oracle; `GOLD_RL_ZONE`: 25–75% frontier RLVR; `TOO_EASY` on frontier: verified SFT trajectory source & open-weights/mid-tier RLVR)",
            f"- **Total Verified Environments:** {len(packed_items)}",
            "",
            "## Task Inventory",
            "",
            "| Harbor Package | Stack | Category | Diff | Files / LOC | Avg Oracle | Calibration (Pass@k) | SHA-256 |",
            "| :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- |",
        ]
        for item in packed_items:
            datasheet_lines.append(
                f"| `{item['harbor_name']}` | {item['stack']} | {item['category']} | {item['difficulty']} "
                f"| {item['code_files']} / {item['code_loc']} | {item['avg_oracle_sec']:.2f}s | {item['calibration']} | `{item['sha256'][:12]}` |"
            )
        (out_root / "DATASHEET.md").write_text("\n".join(datasheet_lines) + "\n", encoding="utf-8")
        (out_root / "README.md").write_text("\n".join(datasheet_lines) + "\n", encoding="utf-8")

        # Single-file bundle archive ready for registry or S3 delivery
        bundle_tar = base_dist / f"{batch_id}.tar.gz"
        with tarfile.open(bundle_tar, "w:gz") as tf:
            tf.add(out_root, arcname=batch_id)

        with conn:
            conn.execute(
                """
                INSERT INTO batches (batch_id, output_dir, task_count, manifest_path)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(batch_id) DO UPDATE SET
                    output_dir = excluded.output_dir,
                    task_count = excluded.task_count,
                    manifest_path = excluded.manifest_path
                """,
                (batch_id, str(out_root), len(packed_items), str(manifest_path)),
            )
    finally:
        conn.close()

    return out_root
