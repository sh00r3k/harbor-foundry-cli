"""Unit tests for rl-foundry v1.0 closed-loop Harbor 1.3 pipeline."""

from __future__ import annotations

import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from rl_foundry.calibrator import TrialOutcome, _decode_stream, _ensure_valid_agent_trials, classify_band
from rl_foundry.config import HARBOR_CANARY_GUID
from rl_foundry.linter import lint_task
from rl_foundry.miner import check_repo_allowed
from rl_foundry.packager import pack_batch
from rl_foundry.verifier import compute_task_sha256


def _make_valid_prod_task(root: Path, name: str = "sample-task") -> Path:
    tdir = root / name
    (tdir / "environment" / "src").mkdir(parents=True)
    (tdir / "solution").mkdir(parents=True)
    (tdir / "tests").mkdir(parents=True)

    (tdir / "task.toml").write_text(
        f"# harbor-canary GUID {HARBOR_CANARY_GUID}\n"
        'schema_version = "1.3"\n\n'
        "[task]\n"
        f'name = "rlfoundry/{name}"\n'
        'description = "Fix atomic settlement"\n\n'
        "[metadata]\n"
        'difficulty = "hard"\n'
        'category = "concurrency"\n'
        'stack = "Python 3.12"\n\n'
        "[verifier]\n"
        "timeout_sec = 180.0\n\n"
        "[agent]\n"
        "timeout_sec = 600.0\n\n"
        "[environment]\n"
        'network_mode = "no-network"\n'
        'os = "linux"\n',
        encoding="utf-8",
    )
    (tdir / "instruction.md").write_text(
        f"<!-- harbor-canary GUID {HARBOR_CANARY_GUID} -->\n\n"
        "# Fix Atomic Settlement\n\n"
        "The billing service exposes `/api/v1/settle` and returns `invalid_tariff_error` when a plan is unknown.\n"
        "Ensure concurrent webhook deliveries never double-credit an account and roll back failed claims cleanly "
        "so subsequent valid retries succeed without losing customer funds.\n",
        encoding="utf-8",
    )
    (tdir / "environment" / "Dockerfile").write_text(
        f"# harbor-canary GUID {HARBOR_CANARY_GUID}\nFROM python:3.12-slim\nWORKDIR /app\nCOPY src /app/src\n",
        encoding="utf-8",
    )
    for i in range(5):
        lines = [f"def fn_{i}_{j}(x: int) -> int:\n    return x + {j}\n" for j in range(30)]
        (tdir / "environment" / "src" / f"mod_{i}.py").write_text("".join(lines), encoding="utf-8")

    (tdir / "solution" / "solve.sh").write_text(
        f"#!/usr/bin/env bash\n# harbor-canary GUID {HARBOR_CANARY_GUID}\nset -e\necho ok\n",
        encoding="utf-8",
    )
    (tdir / "tests" / "test.sh").write_text(
        f"#!/usr/bin/env bash\n# harbor-canary GUID {HARBOR_CANARY_GUID}\n"
        'mkdir -p /logs/verifier\n# checks "/api/v1/settle" and "invalid_tariff_error"\n'
        "echo 1 > /logs/verifier/reward.txt\n",
        encoding="utf-8",
    )
    return tdir


class PipelineGateTests(unittest.TestCase):
    def test_nda_firewall_blocks_corporate_paths(self) -> None:
        for blocked in (
            "/opt/private-client/secret-erp",
            "/srv/corp-monorepo/billing-core",
            "/work/nda-workspaces/internal-itsm",
        ):
            ok, reason = check_repo_allowed(blocked)
            self.assertFalse(ok, f"Expected {blocked} to be blocked")
            self.assertIn("NDA firewall", reason)
        ok_override, _ = check_repo_allowed("/opt/private-client/secret-erp", allow_donor=True)
        self.assertTrue(ok_override)

    def test_valid_prod_task_passes_all_11_gates_including_native_harbor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = _make_valid_prod_task(Path(tmp))
            rep = lint_task(tdir)
            self.assertTrue(rep.passed, f"Unexpected errors: {rep.errors}")
            self.assertGreaterEqual(rep.code_files, 5)
            self.assertGreaterEqual(rep.code_loc, 250)

    def test_missing_canary_and_missing_reward_file_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = _make_valid_prod_task(Path(tmp))
            (tdir / "tests" / "test.sh").write_text("#!/usr/bin/env bash\npytest /tests\n", encoding="utf-8")
            rep = lint_task(tdir, validate_native_harbor=False)
            self.assertFalse(rep.passed)
            self.assertTrue(any("Gate 1: Canary" in e for e in rep.errors))
            self.assertTrue(any("Gate 5: Reward Contract" in e for e in rep.errors))

    def test_toy_single_file_task_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = _make_valid_prod_task(Path(tmp))
            for idx in range(1, 5):
                (tdir / "environment" / "src" / f"mod_{idx}.py").unlink()
            rep = lint_task(tdir, validate_native_harbor=False)
            self.assertFalse(rep.passed)
            self.assertTrue(any("Gate 4: Anti-Toy" in e for e in rep.errors))

    def test_stcg_undocumented_error_code_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = _make_valid_prod_task(Path(tmp))
            (tdir / "tests" / "test.sh").write_text(
                f"#!/usr/bin/env bash\n# harbor-canary GUID {HARBOR_CANARY_GUID}\n"
                '# asserts "secret_undocumented_error"\necho 1 > /logs/verifier/reward.txt\n',
                encoding="utf-8",
            )
            rep = lint_task(tdir, validate_native_harbor=False)
            self.assertFalse(rep.passed)
            self.assertTrue(any("Gate 8: STCG" in e for e in rep.errors))

    def test_nda_brand_and_dockerfile_cheat_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = _make_valid_prod_task(Path(tmp))
            (tdir / "environment" / "Dockerfile").write_text(
                f"# harbor-canary GUID {HARBOR_CANARY_GUID}\nFROM python:3.12-slim\nCOPY tests /app/tests\n",
                encoding="utf-8",
            )
            (tdir / "environment" / "src" / "mod_0.py").write_text("# ported from acme-proprietary\n", encoding="utf-8")
            rep = lint_task(tdir, validate_native_harbor=False)
            self.assertFalse(rep.passed)
            self.assertTrue(any("Gate 5: Anti-Cheat" in e for e in rep.errors))
            self.assertTrue(any("Gate 10: NDA/Brand Firewall" in e for e in rep.errors))

            (tdir / "environment" / "src" / "mod_0.py").write_text("# internal project-aurora token\n", encoding="utf-8")
            with unittest.mock.patch.dict("os.environ", {"RLF_FORBID_TERMS": "project-aurora,corp-secret"}):
                rep_env = lint_task(tdir, validate_native_harbor=False)
                self.assertTrue(any("Gate 10: NDA/Brand Firewall" in e for e in rep_env.errors))

    def test_packager_builds_valid_harbor_dataset_manifest_and_blocks_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tdir = _make_valid_prod_task(root, "verified-task")
            vdir = root / "verified"
            vdir.mkdir()
            dist = root / "dist"
            db_file = root / "test.db"

            sha = compute_task_sha256(tdir)
            (vdir / "verified-task.json").write_text(
                json.dumps(
                    {
                        "task_id": "verified-task",
                        "sha256": sha,
                        "passed": True,
                        "code_files": 5,
                        "code_loc": 300,
                        "oracle_runs": 3,
                        "avg_oracle_sec": 1.25,
                    }
                ),
                encoding="utf-8",
            )
            out = pack_batch("batch-test", [tdir], dist_root=dist, verified_dir=vdir, db_path=db_file)
            self.assertTrue((out / "dataset.toml").is_file())
            self.assertTrue((out / "metric.py").is_file())
            self.assertTrue((dist / "batch-test.tar.gz").is_file())

            (tdir / "instruction.md").write_text((tdir / "instruction.md").read_text() + "\nextra\n")
            with self.assertRaises(ValueError):
                pack_batch("batch-test-2", [tdir], dist_root=dist, verified_dir=vdir, db_path=db_file)

    def test_calibration_band_classification(self) -> None:
        self.assertEqual(classify_band(0.0), "FRONTIER_HARD")
        self.assertEqual(classify_band(0.25), "GOLD_RL_ZONE")
        self.assertEqual(classify_band(0.50), "GOLD_RL_ZONE")
        self.assertEqual(classify_band(1.0), "TOO_EASY")

    def test_inline_bug_hint_comment_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = _make_valid_prod_task(Path(tmp))
            (tdir / "environment" / "src" / "mod_0.py").write_text(
                "# BUG: missing lock around claim\n" + (tdir / "environment" / "src" / "mod_0.py").read_text(),
                encoding="utf-8",
            )
            rep = lint_task(tdir, validate_native_harbor=False)
            self.assertFalse(rep.passed)
            self.assertTrue(any("Gate 12: Anti-Hint" in e for e in rep.errors))

    def test_calibrator_rejects_quota_or_auth_failures_without_edits(self) -> None:
        out_dir = Path("/tmp/cal-test")
        with self.assertRaises(RuntimeError):
            _ensure_valid_agent_trials(
                "codex",
                [
                    TrialOutcome(trial=1, reward=0.0, duration_sec=15.0, diff_lines=0, agent_exit_code=1),
                    TrialOutcome(trial=2, reward=0.0, duration_sec=14.5, diff_lines=0, agent_exit_code=1),
                ],
                ["", ""],
                out_dir,
            )
        with self.assertRaises(RuntimeError):
            _ensure_valid_agent_trials(
                "claude",
                [TrialOutcome(trial=1, reward=0.0, duration_sec=5.0, diff_lines=0, agent_exit_code=0)],
                ["Failed to authenticate: this login reached its time limit"],
                out_dir,
            )
        # Timeout (124) or clean exit with zero diff (genuine failure without quota error) is allowed
        _ensure_valid_agent_trials(
            "opencode",
            [TrialOutcome(trial=1, reward=0.0, duration_sec=480.0, diff_lines=0, agent_exit_code=124)],
            ["[TIMEOUT]"],
            out_dir,
        )
        self.assertEqual(_decode_stream(b"partial trace\n"), "partial trace\n")
        self.assertEqual(_decode_stream(None), "")


if __name__ == "__main__":
    unittest.main()
