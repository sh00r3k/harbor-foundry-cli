"""12-Gate Production Linter for Official Harbor 0.20.0 (schema_version = '1.3') Tasks."""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .config import (
    CODE_EXTENSIONS,
    HARBOR_REQUIRED_FILES,
    HARBOR_UV_PYTHON,
    MIN_PROD_CODE_FILES,
    MIN_PROD_CODE_LOC,
    ORG_TASK_NAME_RE,
    SECRET_PATTERNS,
    get_forbidden_terms,
)


@dataclass
class LintReport:
    task_dir: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    code_files: int = 0
    code_loc: int = 0

    @property
    def passed(self) -> bool:
        return len(self.errors) == 0


def lint_task(
    task_dir: str | Path,
    extra_forbidden: list[str] | None = None,
    allow_minimal: bool = False,
    validate_native_harbor: bool = True,
) -> LintReport:
    tdir = Path(task_dir).resolve()
    report = LintReport(task_dir=str(tdir))

    # Gate 1: Required Harbor files & canary provenance strings
    for rel in HARBOR_REQUIRED_FILES:
        fp = tdir / rel
        if not fp.is_file():
            report.errors.append(f"[Gate 1: Layout] Missing required Harbor file: {rel}")
        else:
            head_lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()[:3]
            if not any("canary" in ln.lower() for ln in head_lines):
                report.errors.append(f"[Gate 1: Canary] {rel} is missing leading harbor-canary GUID comment")

    # Gate 2: Official Harbor 1.3 task.toml schema
    toml_path = tdir / "task.toml"
    if toml_path.is_file():
        try:
            cfg = tomllib.loads(toml_path.read_text(encoding="utf-8"))
            if cfg.get("schema_version") != "1.3":
                report.errors.append("[Gate 2: Schema] task.toml must declare schema_version = '1.3' (Harbor 0.20+)")
            task_sec = cfg.get("task", {})
            meta_sec = cfg.get("metadata", {})
            agent_sec = cfg.get("agent", {})
            ver_sec = cfg.get("verifier", {})
            env_sec = cfg.get("environment", {})

            tname = task_sec.get("name", "")
            if not ORG_TASK_NAME_RE.match(str(tname)) or ".." in str(tname):
                report.errors.append(f"[Gate 2: Schema] [task].name must be in 'org/name' format (got {tname!r})")
            if not task_sec.get("description"):
                report.errors.append("[Gate 2: Schema] [task].description must not be empty")
            for mkey in ("difficulty", "category"):
                if not meta_sec.get(mkey):
                    report.errors.append(f"[Gate 2: Schema] [metadata].{mkey} is required")

            agent_to = agent_sec.get("timeout_sec", 0)
            ver_to = ver_sec.get("timeout_sec", 0)
            if not isinstance(agent_to, (int, float)) or agent_to < 120:
                report.errors.append("[Gate 2: Schema] [agent].timeout_sec must be >= 120")
            if not isinstance(ver_to, (int, float)) or ver_to < 30:
                report.errors.append("[Gate 2: Schema] [verifier].timeout_sec must be >= 30")
            if env_sec.get("network_mode") != "no-network":
                report.errors.append("[Gate 2: Schema] [environment].network_mode must be 'no-network' for offline RLVR")
        except Exception as exc:
            report.errors.append(f"[Gate 2: Schema] Invalid TOML in task.toml: {exc}")

    # Gate 3: instruction.md completeness & anti-spoiler check
    instr_path = tdir / "instruction.md"
    instr_text = ""
    if instr_path.is_file():
        instr_text = instr_path.read_text(encoding="utf-8", errors="replace")
        if len(instr_text.strip()) < 220:
            report.errors.append("[Gate 3: Prompt] instruction.md is too short (<220 chars)")
        if "/logs/verifier/reward.txt" in instr_text or "/solution/" in instr_text:
            report.errors.append("[Gate 3: Prompt] instruction.md leaks internal verifier/solution paths")
        spoiler_rx = re.compile(
            r"\b(?:AsyncLocal|ContextVar|BEGIN IMMEDIATE|SemaphoreSlim|hmac\.Equal|\.Unmap\(\))\b"
        )
        m_sp = spoiler_rx.search(instr_text)
        if m_sp and not allow_minimal and tdir.name != "_template":
            report.warnings.append(
                f"[Gate 3: Spoiler Warning] instruction.md names low-level fix primitive '{m_sp.group(0)}' (prefer symptom-only prompts)"
            )

    # Gate 4: Anti-Toy Complexity Gate inside environment/
    env_dir = tdir / "environment"
    if env_dir.is_dir():
        c_files = 0
        c_loc = 0
        for r, dirs, files in os.walk(env_dir):
            dirs[:] = [d for d in dirs if d not in ("bin", "obj", "node_modules", ".venv", "__pycache__", "vendor")]
            for fname in files:
                if Path(fname).suffix.lower() in CODE_EXTENSIONS:
                    c_files += 1
                    fpath = Path(r) / fname
                    raw_code = fpath.read_text(encoding="utf-8", errors="ignore")
                    if not allow_minimal and tdir.name != "_template":
                        if re.search(r"(?://|#|\*)\s*BUG\b", raw_code, flags=re.IGNORECASE):
                            report.errors.append(
                                f"[Gate 12: Anti-Hint] Inline 'BUG' comment left inside environment source file: {fpath.relative_to(tdir)}"
                            )
                    lines = raw_code.splitlines()
                    c_loc += sum(1 for ln in lines if ln.strip() and not ln.strip().startswith(("//", "#")))
        report.code_files = c_files
        report.code_loc = c_loc
        if not allow_minimal and tdir.name != "_template":
            if c_files < MIN_PROD_CODE_FILES or c_loc < MIN_PROD_CODE_LOC:
                report.errors.append(
                    f"[Gate 4: Anti-Toy] Environment has only {c_files} code files / {c_loc} LOC "
                    f"(minimum for production RL task: {MIN_PROD_CODE_FILES} files and {MIN_PROD_CODE_LOC} LOC)"
                )

    # Gate 5: Anti-Cheat Dockerfile isolation + Harbor reward file contract
    df_path = env_dir / "Dockerfile"
    if df_path.is_file():
        df_text = df_path.read_text(encoding="utf-8", errors="replace")
        for line in df_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.match(r"^(?:COPY|ADD)\b.*\b(?:tests|solution|task\.toml)\b", stripped, flags=re.IGNORECASE):
                report.errors.append(f"[Gate 5: Anti-Cheat] Dockerfile copies forbidden verifier/solution path: {stripped}")

    test_sh = tdir / "tests" / "test.sh"
    if test_sh.is_file():
        tsh_text = test_sh.read_text(encoding="utf-8", errors="replace")
        if "/logs/verifier/reward.txt" not in tsh_text:
            report.errors.append("[Gate 5: Reward Contract] tests/test.sh must write 1 or 0 to /logs/verifier/reward.txt")
        if "/harbor_tests" in tsh_text:
            report.errors.append("[Gate 5: Mount Path] tests/test.sh uses legacy /harbor_tests instead of official /tests")

    # Gate 6: Offline execution hygiene in solve.sh / test.sh
    for script_rel in ("solution/solve.sh", "tests/test.sh"):
        sp = tdir / script_rel
        if sp.is_file():
            stext = sp.read_text(encoding="utf-8", errors="replace")
            ext_urls = [
                m.group(0)
                for m in re.finditer(r"https?://([^\s/'\"]+)", stext)
                if not m.group(1).startswith(("127.0.0.1", "localhost", "0.0.0.0"))
            ]
            if ext_urls:
                report.errors.append(f"[Gate 6: Offline] {script_rel} references external URL(s) incompatible with no-network: {ext_urls}")

    # Gates 7, 8, 9, 10: Git leak, STCG, Secret Firewall, NDA/Brand Firewall
    forbidden = [t.lower() for t in get_forbidden_terms(extra_forbidden)]
    test_literals: set[str] = set()

    for root, dirs, files in os.walk(tdir):
        if ".git" in dirs:
            report.errors.append(f"[Gate 7: Git Leak] .git directory present inside task: {Path(root) / '.git'}")
            dirs.remove(".git")
        dirs[:] = [d for d in dirs if d not in ("bin", "obj", "node_modules", "__pycache__")]
        for fname in files:
            fpath = Path(root) / fname
            rel = fpath.relative_to(tdir).as_posix()
            try:
                text = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue

            for label, rx in SECRET_PATTERNS:
                if rx.search(text):
                    report.errors.append(f"[Gate 9: Secret Firewall] {label} pattern detected in {rel}")

            low = text.lower()
            for term in forbidden:
                if term in low:
                    report.errors.append(f"[Gate 10: NDA/Brand Firewall] Forbidden identifier '{term}' found in {rel}")

            if rel.startswith("tests/"):
                for m in re.finditer(r'"((?:/api/[a-z0-9/_-]+)|(?:[a-z]+_[a-z]+_error))"', text):
                    test_literals.add(m.group(1))

    if instr_text and test_literals:
        for lit in sorted(test_literals):
            if lit not in instr_text:
                report.errors.append(
                    f"[Gate 8: STCG] Test asserts exact literal '{lit}' which is not documented in instruction.md"
                )

    # Gate 11: Native Harbor 0.20+ Pydantic Task parser validation
    if validate_native_harbor and not report.errors and HARBOR_UV_PYTHON.is_file():
        proc = subprocess.run(
            [
                str(HARBOR_UV_PYTHON),
                "-c",
                "import sys; from harbor.models.task.task import Task; t = Task(sys.argv[1]); assert t.config.schema_version == '1.3'",
                str(tdir),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout).strip().splitlines()[-1:]
            report.errors.append(f"[Gate 11: Native Harbor SDK] Failed Harbor Task() validation: {' '.join(err_msg)}")

    return report
