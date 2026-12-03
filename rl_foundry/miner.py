"""Repository commit miner supporting both TDD repos and large enterprise monorepos (e.g. C#)."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .config import CODE_EXTENSIONS, get_deny_paths, get_deny_remotes
from .db import connect_db

TEST_MARKERS = ("test", "spec", "__tests__", "_test.")

HIGH_VALUE_KEYWORDS: dict[str, tuple[str, int]] = {
    "race": ("concurrency-tx", 22),
    "concurren": ("concurrency-tx", 22),
    "atomic": ("concurrency-tx", 20),
    "транзакц": ("concurrency-tx", 20),
    "transaction": ("concurrency-tx", 18),
    "idempot": ("concurrency-tx", 20),
    "lock": ("concurrency-tx", 16),
    "deadlock": ("concurrency-tx", 20),
    "semaphore": ("concurrency-tx", 18),
    "овердрафт": ("concurrency-tx", 16),
    "леджер": ("concurrency-tx", 14),
    "ledger": ("concurrency-tx", 14),
    "mq ": ("distributed-mq", 18),
    "eventbus": ("distributed-mq", 18),
    "stability": ("distributed-mq", 14),
    "cache": ("caching-consistency", 16),
    "кеш": ("caching-consistency", 16),
    "invalidate": ("caching-consistency", 18),
    "vuln": ("auth-security", 22),
    "cve": ("auth-security", 22),
    "idor": ("auth-security", 22),
    "bypass": ("auth-security", 20),
    "permission": ("auth-security", 16),
    "access": ("auth-security", 15),
    "auth": ("auth-security", 14),
    "token": ("auth-security", 16),
    "claim": ("state-machine", 14),
    "reconcil": ("state-machine", 14),
    "retry": ("state-machine", 12),
    "state": ("state-machine", 10),
    "strategy": ("architecture-domain", 12),
    "migrat": ("infra-schema", 10),
}

FIX_SIGNAL_WORDS = (
    "fix", "исправ", "баг", "ошибк", "concurren", "stability",
    "invalidate", "race", "deadlock", "leak",
)


@dataclass
class MinedCandidate:
    repo_name: str
    repo_path: str
    sha: str
    commit_date: str
    subject: str
    category: str
    score: int
    code_files: list[str]
    test_files: list[str]
    insertions: int
    deletions: int


def run_git(repo: str, args: list[str]) -> str:
    return subprocess.check_output(
        ["git", "-C", repo, *args],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=30,
    )


def check_repo_allowed(repo_path: str, allow_donor: bool = False) -> tuple[bool, str]:
    if allow_donor:
        return True, "(explicit --allow-donor)"
    norm_path = os.path.abspath(os.path.expanduser(repo_path)).replace("\\", "/").lower()
    for bad_path in get_deny_paths():
        if bad_path.lower() in norm_path:
            return False, f"NDA firewall blocked path matching '{bad_path}'"
    try:
        remotes = run_git(repo_path, ["remote", "-v"])
    except Exception:
        return True, "(local-only)"
    low = remotes.lower()
    for bad_rem in get_deny_remotes():
        if bad_rem.lower() in low:
            return False, f"NDA firewall blocked corporate remote matching '{bad_rem}'"
    first = remotes.splitlines()[0].split()[1] if remotes.strip() else "(local-only)"
    if "@" in first and first.startswith("http"):
        first = "https://" + first.split("@", 1)[1]
    return True, first


def is_test_file(path: str) -> bool:
    low = path.lower()
    return any(m in low for m in TEST_MARKERS)


def score_commit(
    subject: str,
    code_files: list[str],
    test_files: list[str],
    ins: int,
    dels: int,
) -> tuple[str, int, int]:
    score = 18
    category = "general-swe"
    low_subj = subject.lower()

    best_kw_bonus = 0
    for kw, (cat, pts) in HIGH_VALUE_KEYWORDS.items():
        if kw in low_subj and pts > best_kw_bonus:
            best_kw_bonus = pts
            category = cat
    score += best_kw_bonus

    n_code = len(code_files)
    if 3 <= n_code <= 16:
        score += 22
    elif n_code == 2:
        score += 12
    elif 16 < n_code <= 30:
        score += 14

    n_tests = len(test_files)
    score += min(22, n_tests * 5)

    churn = ins + dels
    if 60 <= churn <= 700:
        score += 18
    elif 30 <= churn < 60 or 700 < churn <= 1200:
        score += 10

    has_fix_word = any(w in low_subj for w in FIX_SIGNAL_WORDS)
    if has_fix_word:
        score += 10

    return category, min(100, score), best_kw_bonus


def mine_repository(
    repo_path: str,
    limit: int = 5000,
    min_code_files: int = 2,
    include_untested_fixes: bool = True,
    allow_donor: bool = False,
    db_path: Path | None = None,
) -> list[MinedCandidate]:
    abs_repo = os.path.abspath(os.path.expanduser(repo_path))
    allowed, reason = check_repo_allowed(abs_repo, allow_donor=allow_donor)
    if not allowed:
        raise PermissionError(f"{abs_repo}: {reason}")

    repo_name = os.path.basename(abs_repo)
    raw = run_git(
        abs_repo,
        ["log", f"-n{limit}", "--no-merges", "--date=short", "--format=COMMIT|%H|%ad|%s", "--numstat"],
    )

    found: list[MinedCandidate] = []
    cur_sha = cur_date = cur_subj = ""
    code_files: list[str] = []
    test_files: list[str] = []
    ins = dels = 0

    def flush() -> None:
        if not cur_sha or len(code_files) < min_code_files or len(code_files) > 35:
            return
        churn = ins + dels
        if not (30 <= churn <= 1500):
            return
        cat, sc, kw_bonus = score_commit(cur_subj, code_files, test_files, ins, dels)
        low_s = cur_subj.lower()
        # Accept either commits with tests OR high-signal multi-file architectural bugfixes in legacy repos
        if len(test_files) == 0:
            if not include_untested_fixes:
                return
            if kw_bonus < 14 and not any(w in low_s for w in FIX_SIGNAL_WORDS):
                return
            if len(code_files) < 3:
                return

        found.append(
            MinedCandidate(
                repo_name=repo_name,
                repo_path=abs_repo,
                sha=cur_sha[:12],
                commit_date=cur_date,
                subject=cur_subj,
                category=cat,
                score=sc,
                code_files=list(code_files),
                test_files=list(test_files),
                insertions=ins,
                deletions=dels,
            )
        )

    for line in raw.splitlines():
        if line.startswith("COMMIT|"):
            flush()
            _, cur_sha, cur_date, cur_subj = line.split("|", 3)
            code_files, test_files, ins, dels = [], [], 0, 0
        elif "\t" in line:
            parts = line.split("\t", 2)
            if len(parts) != 3 or parts[0] == "-":
                continue
            a, d, path = int(parts[0]), int(parts[1]), parts[2]
            if os.path.splitext(path.lower())[1] not in CODE_EXTENSIONS:
                continue
            ins += a
            dels += d
            if is_test_file(path):
                test_files.append(path)
            else:
                code_files.append(path)
    flush()

    found.sort(key=lambda c: (c.score, len(c.test_files), c.insertions + c.deletions), reverse=True)

    conn = connect_db(db_path)
    with conn:
        for c in found:
            conn.execute(
                """
                INSERT INTO candidates (
                    repo_name, repo_path, sha, commit_date, subject, category, score,
                    code_files_json, test_files_json, insertions, deletions
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(repo_name, sha) DO UPDATE SET
                    score = excluded.score,
                    category = excluded.category
                """,
                (
                    c.repo_name,
                    c.repo_path,
                    c.sha,
                    c.commit_date,
                    c.subject,
                    c.category,
                    c.score,
                    json.dumps(c.code_files, ensure_ascii=False),
                    json.dumps(c.test_files, ensure_ascii=False),
                    c.insertions,
                    c.deletions,
                ),
            )
    conn.close()
    return found


def mine_many(repos: Iterable[str], limit: int = 5000, db_path: Path | None = None) -> dict[str, list[MinedCandidate]]:
    out: dict[str, list[MinedCandidate]] = {}
    for r in repos:
        out[r] = mine_repository(r, limit=limit, db_path=db_path)
    return out
