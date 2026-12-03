"""Code-free Bug Recipe extractor and catalog manager.

Extracts ONLY structural architectural metadata and abstract failure invariants
from a mined commit—never copying donor source lines—so the recipe can safely
drive both Open-Source Bug Transplanting and proprietary Fake World tasks.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from .config import RECIPES_DIR, ensure_dirs, get_forbidden_terms
from .db import connect_db
from .miner import check_repo_allowed


def scrub_donor_terms(text: str) -> str:
    cleaned = text
    for term in get_forbidden_terms():
        cleaned = re.sub(re.escape(term), "[REDACTED_BRAND]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"https?://\S+", "[REDACTED_URL]", cleaned)
    cleaned = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[REDACTED_EMAIL]", cleaned)
    return cleaned


def infer_layers(paths: list[str]) -> list[str]:
    layers: set[str] = set()
    for p in paths:
        low = p.lower()
        if "domain" in low or "model" in low or "entit" in low:
            layers.add("domain-model")
        if "infra" in low or "repo" in low or "sql" in low or "store" in low or "db" in low:
            layers.add("persistence-store")
        if "migrat" in low:
            layers.add("schema-migration")
        if "service" in low or "application" in low or "handler" in low or "usecase" in low:
            layers.add("application-service")
        if "worker" in low or "poller" in low or "job" in low or "reconcil" in low:
            layers.add("background-worker")
        if "guard" in low or "auth" in low or "token" in low:
            layers.add("auth-boundary")
    return sorted(layers) or ["application-service"]


def extract_recipe_from_commit(
    repo_path: str,
    sha: str,
    recipe_id: str,
    difficulty: str = "hard",
    db_path: Path | None = None,
    recipes_dir: Path | None = None,
) -> Path:
    ensure_dirs()
    abs_repo = os.path.abspath(os.path.expanduser(repo_path))
    allowed, reason = check_repo_allowed(abs_repo)
    if not allowed:
        raise PermissionError(f"{abs_repo}: {reason}")

    meta_raw = subprocess.check_output(
        ["git", "-C", abs_repo, "show", "-s", "--format=%H%n%s%n%b", sha],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=10,
    )
    files_raw = subprocess.check_output(
        ["git", "-C", abs_repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=10,
    )

    lines = meta_raw.splitlines()
    full_sha = lines[0].strip()
    subject = scrub_donor_terms(lines[1].strip() if len(lines) > 1 else "")
    body_lines = [
        scrub_donor_terms(ln.strip())
        for ln in lines[2:]
        if ln.strip() and not ln.lower().startswith(("co-authored-by:", "claude-session:", "signed-off-by:"))
    ]
    touched_paths = [p.strip() for p in files_raw.splitlines() if p.strip()]
    layers = infer_layers(touched_paths)

    low_all = (subject + " " + " ".join(body_lines)).lower()
    if any(k in low_all for k in ("транзакц", "transaction", "atomic", "race", "овердрафт", "claim")):
        category = "concurrency-and-transactions"
        failure_mode = "Non-atomic multi-step state transition + concurrent check-then-act race"
    elif any(k in low_all for k in ("vuln", "idor", "auth", "confirm", "entitlement")):
        category = "security-access-control"
        failure_mode = "Broken state/ownership invariant across unverified session boundary"
    else:
        category = "distributed-systems"
        failure_mode = "Cross-module state desynchronization under partial failure"

    recipe_doc = {
        "schema": "rl-foundry-recipe/v1",
        "recipe_id": recipe_id,
        "title": subject,
        "category": category,
        "difficulty": difficulty,
        "donor_provenance": {
            "ownership": "first-party-private",
            "repo_basename": os.path.basename(abs_repo),
            "commit_sha_prefix": full_sha[:12],
            "copied_source_lines": 0,
        },
        "architecture_topology": {
            "required_layers": layers,
            "donor_code_file_count": len([p for p in touched_paths if "spec" not in p and "test" not in p]),
            "donor_test_file_count": len([p for p in touched_paths if "spec" in p or "test" in p]),
        },
        "abstract_bug_mechanics": {
            "failure_mode": failure_mode,
            "sanitized_commit_summary": body_lines[:12],
        },
        "verification_contract": {
            "fail_to_pass": [
                "Concurrent duplicate requests/webhooks must apply side-effects at most once.",
                "Downstream failure during settlement/validation must roll back or compensate claim flag so retries succeed.",
                "Late settlement arriving on timed-out/expired record must transition cleanly if business invariant allows.",
            ],
            "pass_to_pass": [
                "Normal sequential valid operations preserve exact balances and status responses.",
                "Invalid inputs fail fast with deterministic domain error codes without corrupting state.",
            ],
            "anti_cheat_guards": [
                "Verifier mounts read-only outside /app after agent finishes.",
                "Randomized runtime identifiers and amounts prevent hardcoded return values.",
            ],
        },
        "target_tracks": [
            {"track": "fakeworld-dotnet10", "stack": "C# / .NET 10"},
            {"track": "transplant-oss-polyglot", "stack": "Go / Python / Rust"},
        ],
    }

    target_dir = recipes_dir or RECIPES_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{recipe_id}.json"
    out_path.write_text(json.dumps(recipe_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    conn = connect_db(db_path)
    with conn:
        conn.execute(
            """
            INSERT INTO recipes (recipe_id, source_repo, source_sha, category, difficulty, title, failure_mode, recipe_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(recipe_id) DO UPDATE SET
                title = excluded.title,
                failure_mode = excluded.failure_mode,
                recipe_path = excluded.recipe_path
            """,
            (
                recipe_id,
                os.path.basename(abs_repo),
                full_sha[:12],
                category,
                difficulty,
                subject,
                failure_mode,
                str(out_path),
            ),
        )
    conn.close()
    return out_path
