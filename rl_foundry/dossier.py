"""Automated structural diff analyzer and Dual-Track Worker Brief generator.

Reads a donor git commit locally, scrubs every donor namespace/brand/PII token,
extracts structural code patterns (concurrency primitives, DB/cache calls,
exception contracts), and emits ready-to-execute Harbor 1.3 build briefs for
autonomous coding workers (C#/.NET 10 + Python/Go).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from .config import BRIEFS_DIR, HARBOR_CANARY_GUID, ensure_dirs, get_forbidden_terms
from .miner import check_repo_allowed
from .recipes import extract_recipe_from_commit, scrub_donor_terms

CONSTRUCT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Semaphore / Bounded Pool", re.compile(r"\b(?:SemaphoreSlim|Semaphore|Channel<)\b")),
    ("Lock / Monitor", re.compile(r"\b(?:lock\s*\(|Monitor\.|Interlocked\.|Mutex)\b")),
    ("AsyncLocal / Scoped Context", re.compile(r"\b(?:AsyncLocal|ContextVar|AddScoped|GetRequiredService)\b")),
    ("LINQ / Set Algebra", re.compile(r"\.(?:Union|Except|Intersect|SingleOrDefault|SingleAsync|Single)\s*\(")),
    ("Cache Read/Invalidate", re.compile(r"\b(?:IMemoryCache|IDistributedCache|TryRemove|Invalidate|Cache)\b", re.I)),
    ("DB Transaction / Lock", re.compile(r"\b(?:BeginTransaction|BEGIN IMMEDIATE|FOR UPDATE|CommitAsync|Rollback)\b", re.I)),
    ("Cancellation / Drain", re.compile(r"\b(?:CancellationTokenSource|OperationCanceledException|SpinWait|WhenAll)\b")),
)


def _anonymize_diff_symbols(diff_text: str, extra_roots: list[str]) -> str:
    out = scrub_donor_terms(diff_text)
    for root in extra_roots:
        if len(root) >= 3:
            out = re.sub(re.escape(root), "DonorApp", out, flags=re.IGNORECASE)
    # Strip git index hashes and author headers
    filtered: list[str] = []
    for ln in out.splitlines():
        if ln.startswith(("Author:", "Commit:", "index ")):
            continue
        filtered.append(ln)
    return "\n".join(filtered)


def build_worker_dossier(
    repo_path: str,
    sha: str,
    recipe_id: str,
    difficulty: str = "hard",
    allow_donor: bool = False,
    briefs_dir: Path | None = None,
) -> tuple[Path, Path, Path]:
    ensure_dirs()
    abs_repo = os.path.abspath(os.path.expanduser(repo_path))
    allowed, reason = check_repo_allowed(abs_repo, allow_donor=allow_donor)
    if not allowed:
        raise PermissionError(f"{abs_repo}: {reason}")

    recipe_path = extract_recipe_from_commit(
        repo_path=abs_repo,
        sha=sha,
        recipe_id=recipe_id,
        difficulty=difficulty,
    )

    diff_raw = subprocess.check_output(
        ["git", "-C", abs_repo, "show", "--unified=2", "--no-color", sha],
        stderr=subprocess.DEVNULL,
        text=True,
        errors="replace",
        timeout=20,
    )

    repo_base = os.path.basename(abs_repo)
    sanitized_diff = _anonymize_diff_symbols(diff_raw, [repo_base, *get_forbidden_terms()])

    detected_constructs = [
        name for name, rx in CONSTRUCT_PATTERNS if rx.search(diff_raw)
    ] or ["Multi-module state transition"]

    # Extract only +/- structural lines (capped at 120 lines) for pattern reference
    structural_lines: list[str] = []
    for ln in sanitized_diff.splitlines():
        if ln.startswith(("+++ ", "--- ", "@@ ")):
            structural_lines.append(ln[:120])
        elif ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")):
            stripped = ln[1:].strip()
            if stripped and not stripped.startswith(("//", "///", "using ", "import ")):
                structural_lines.append(ln[0] + " " + stripped[:115])
        if len(structural_lines) >= 120:
            break

    out_dir = briefs_dir or BRIEFS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    slug_base = re.sub(r"[^a-z0-9]+", "-", recipe_id.lower()).strip("-")
    dotnet_brief = out_dir / f"{slug_base}-dotnet10.md"
    poly_brief = out_dir / f"{slug_base}-polyglot.md"

    common_digest = "\n".join(structural_lines)
    constructs_md = ", ".join(f"`{c}`" for c in detected_constructs)

    dotnet_brief.write_text(
        f"""# Worker Build Brief — `tasks/dotnet10-{slug_base}` (Harbor 1.3)

## 1. Mission & Clean-Room Rule
Synthesize a clean-room, multi-file **C# / .NET 10** RL environment in `tasks/dotnet10-{slug_base}` inspired ONLY by the abstract failure mechanics below.
- **STRICT CLEAN-ROOM:** Never copy donor class names, namespaces, or business domain terms. Choose a fresh neutral domain (e.g., logistics, cloud billing, API gateway, warehouse scheduling).
- **Minimum Depth:** >= 6 `.cs` files and >= 280 non-comment LOC across `Domain/`, `Infrastructure/`, `Services/`.
- **Harbor 1.3 Contract:**
  - Include `# harbor-canary GUID {HARBOR_CANARY_GUID}` on line 1 of `task.toml`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh` (and HTML comment in `instruction.md`).
  - `[task].name = "rlfoundry/dotnet10-{slug_base}"`, `schema_version = "1.3"`, `[environment].network_mode = "no-network"`.
  - `tests/test.sh` runs from `/tests/test.sh` and writes `1` or `0` to `/logs/verifier/reward.txt`.
  - Pre-warm `/opt/runner-cache/Runner.csproj` inside `Dockerfile` so `dotnet build --no-restore` works 100% offline.

## 2. Detected Technical Primitives
- Primitives involved: {constructs_md}
- Recipe file: `{recipe_path}`

## 3. Anonymized Structural Change Digest (for root-cause inspiration only)
```diff
{common_digest}
```

## 4. Acceptance Loop
Run `./bin/rlf lint tasks/dotnet10-{slug_base}` and `./bin/rlf verify tasks/dotnet10-{slug_base}` until all 12 lint gates and 3x `--network none` Oracle runs pass.
""",
        encoding="utf-8",
    )

    poly_brief.write_text(
        f"""# Worker Build Brief — `tasks/py-{slug_base}` (Harbor 1.3 Twin Track)

## 1. Mission & Clean-Room Rule
Synthesize the **Twin Track** environment in **Python 3.12** (or **Go**) at `tasks/py-{slug_base}` reproducing the same underlying concurrency/state bug mechanics in a completely different stack and neutral domain (2x value multiplier).
- **Minimum Depth:** >= 6 code files and >= 260 non-comment LOC.
- **Harbor 1.3 Contract:**
  - Include `# harbor-canary GUID {HARBOR_CANARY_GUID}` on line 1 of `task.toml`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh` (and HTML comment in `instruction.md`).
  - `[task].name = "rlfoundry/py-{slug_base}"`, `schema_version = "1.3"`, `[environment].network_mode = "no-network"`.
  - `tests/test.sh` runs from `/tests/test.sh`, executes randomized anti-cheat assertions, and writes `1` or `0` to `/logs/verifier/reward.txt`.

## 2. Detected Technical Primitives
- Primitives involved: {constructs_md}
- Recipe file: `{recipe_path}`

## 3. Anonymized Structural Change Digest (for root-cause inspiration only)
```diff
{common_digest}
```

## 4. Acceptance Loop
Run `./bin/rlf lint tasks/py-{slug_base}` and `./bin/rlf verify tasks/py-{slug_base}` until green.
""",
        encoding="utf-8",
    )

    return recipe_path, dotnet_brief, poly_brief
