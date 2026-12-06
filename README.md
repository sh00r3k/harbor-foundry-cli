# harbor-foundry-cli (`rlf`)

[![CI](https://github.com/sh00r3k/harbor-foundry-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/sh00r3k/harbor-foundry-cli/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Release](https://img.shields.io/github/v/release/sh00r3k/harbor-foundry-cli)](https://github.com/sh00r3k/harbor-foundry-cli/releases/latest)

12-gate static linter, air-gapped Podman/Docker verifier, and sandboxed `Pass@k` agent calibrator for **Harbor 0.20+ (`schema_version = "1.3"`)** RLVR software engineering tasks.

Implemented entirely on the **Python 3.11+ standard library** (`tomllib`, `sqlite3`, `tarfile`, `unittest`) with zero required third-party Python packages. When an official `harbor` installation is detected, `rlf` automatically runs native Pydantic `Task` and `DatasetManifest` validation alongside its static and container gates.

Companion sample environments verified with this CLI: [`sh00r3k/harbor-enterprise-rl-samples`](https://github.com/sh00r3k/harbor-enterprise-rl-samples).

## Install in one command

Run directly without cloning (`harbor-foundry` and `rlf` console scripts are exposed via [`pyproject.toml`](./pyproject.toml)):

```bash
# Run the 12-gate linter from PyPI in an ephemeral uv environment
uvx harbor-foundry lint ./tasks/my-task

# Or run directly from the Git repository before/without PyPI
uvx --from git+https://github.com/sh00r3k/harbor-foundry-cli harbor-foundry lint ./tasks/my-task

# Persistent isolated CLI installation (provides `harbor-foundry` and `rlf`)
pipx install harbor-foundry
```

### Lint a Harbor task in CI in 3 lines of YAML

External Harbor and RLVR task authors can gate pull requests with the bundled composite GitHub Action ([`action.yml`](./action.yml)):

```yaml
- uses: sh00r3k/harbor-foundry-cli@v0.2.0
  with:
    path: tasks/my-task
```

Optional inputs: `forbid` (comma-separated NDA/brand identifiers blocked by Gate 10), `allow-minimal` (`"true"` for reference templates below the Gate 4 floor), `harbor-sdk` (`"true"` to install `harbor>=0.20.0` for Gate 11 Pydantic validation), and `python-version` (default `"3.12"`). Step output `passed` equals `"true"` when all 12 gates pass. See [`.github/workflows/action-selftest.yml`](./.github/workflows/action-selftest.yml) and [`.github/workflows/lint-task.yml`](./.github/workflows/lint-task.yml).

---

## Architecture & Pipeline Stages

```mermaid
flowchart LR
    Source["Authorized Git history"] --> Brief["mine / dossier"]
    Brief --> Task["Harbor task"]
    Task --> Lint["lint"]
    Lint --> Verify["verify: NOP and Oracle"]
    Verify --> Cert["Task digest certificate"]
    Cert --> Pack["pack"]
    Verify --> Cal["calibrate: blind trials"]
```

### 1. 12-Gate Static Linter (`rlf lint`)

Every candidate task directory is checked before container build:

| Gate | Name | Enforcement |
| :--- | :--- | :--- |
| **Gate 1** | Layout & Canary | Requires `task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`, each stamped with the Harbor canary GUID header. |
| **Gate 2** | Harbor 1.3 Schema | Validates `schema_version = "1.3"`, `org/name` package identifier, `difficulty`/`category` metadata, agent/verifier timeouts, and `network_mode = "no-network"`. |
| **Gate 3** | Prompt Hygiene | Enforces minimum specification depth, blocks `/solution/` or `/logs/verifier/reward.txt` path leaks, and warns on low-level fix primitive spoilers. |
| **Gate 4** | Anti-Toy Floor | Rejects trivial tasks below minimum non-comment source complexity (`>= 5` source files and `>= 250` non-comment LOC inside `environment/`). |
| **Gate 5** | Anti-Cheat & Reward | Rejects `Dockerfile` `COPY`/`ADD` instructions referencing `tests`, `solution`, or `task.toml`; requires `tests/test.sh` to write to `/logs/verifier/reward.txt`. |
| **Gate 6** | Offline Scripts | Rejects external `http(s)://` URLs inside `solution/solve.sh` and `tests/test.sh` (loopback addresses permitted). |
| **Gate 7** | Git History Leak | Blocks stray `.git` directories inside task trees so commit logs cannot leak solutions to agents. |
| **Gate 8** | Spec-Test Alignment (`STCG`) | Extracts `/api/...` routes and `*_error` domain literals asserted in `tests/` and verifies each literal is documented in `instruction.md`. |
| **Gate 9** | Secret Firewall | Scans all text files against AWS key, PEM private key, GitHub token, OpenAI/Anthropic key, and bot token patterns. |
| **Gate 10** | NDA / Brand Firewall | Blocks forbidden organization/project identifiers configured via `RLF_FORBID_TERMS` and `--forbid`. |
| **Gate 11** | Native Harbor SDK | Executes `harbor.models.task.task.Task` validation when `harbor` is installed locally. |
| **Gate 12** | Anti-Hint Scanner | Rejects inline `# BUG` / `// BUG` / `* BUG` comments left inside `environment/` source files. |

### 2. 3-Phase Air-Gapped Container Verifier (`rlf verify`)

Runs against either `podman` or `docker` (auto-detected from `PATH`):

1. **Phase 1 — Baseline `NOP` (`reward == 0.0`):** Runs `/tests/test.sh` inside a fresh container with `--network none` and `:ro` test mounts before any patch is applied. Fails if `reward.txt` is missing or `> 0.0`.
2. **Phase 2 — Read-Only Mount Anti-Tamper:** Verifies `/tests` cannot be modified from inside the runtime container.
3. **Phase 3 — Cold `Oracle` (`N` runs, `reward == 1.0`):** Executes `bash /solution/solve.sh && bash /tests/test.sh` across `N` independent `--network none` containers (`default: 3`) and records a SHA-256 verification certificate in `build/verified/<task>.json` and SQLite (`state/foundry.db`).

### 3. Sandboxed `Pass@k` Calibrator (`rlf calibrate`)

- Extracts **only** `/app` from the built task image into an isolated temporary workspace (`tests/` and `solution/` are never present on disk in the workspace).
- Strips canary headers from `instruction.md` and runs `k` trials with `codex`, `claude`, `opencode`, `nop`, or `oracle`.
- Distinguishes genuine `0%` model failures from broken rollouts: raises an explicit error if trials fail with zero file edits due to CLI authentication or quota exhaustion.
- Replays each trial's modified `/app` inside an offline `--network none` verifier container, stores `.patch` trajectories and logs in `build/calibrations/<task>/`, and classifies pass rates into `FRONTIER_HARD` (`0%`), `GOLD_RL_ZONE` (`>0%..75%`), or `TOO_EASY` (`>75%`).

### 4. Dataset Exporter & Commit Miner (`rlf pack`, `rlf mine`, `rlf dossier`)

- **`rlf pack`** verifies SHA-256 certificates against current task trees (blocking post-verification tampering), generates `dataset.toml`, `metric.py`, `manifest.json`, `DATASHEET.md`, per-task archives, and a deterministic `<batch>.tar.gz` bundle.
- **`rlf mine` / `rlf extract-recipe` / `rlf dossier`** score historical bugfix commits by concurrency/security/transaction signals and emit code-free structural bug recipes plus dual-track clean-room authoring briefs.

---

## Quickstart

Requires **Python 3.11+** and either **Podman** or **Docker** for container verification/calibration.

```bash
# Run the test suite
python3 -m unittest discover -s tests -v

# Lint the included minimal reference template
./bin/rlf lint tasks/_template --allow-minimal

# Run full 12-gate lint + 3x --network none container verification on a production task
harbor-foundry lint /path/to/task-dir
harbor-foundry verify /path/to/task-dir --runs 3

# Measure blind Pass@4 with an external coding agent
harbor-foundry calibrate /path/to/task-dir --agent codex -k 4 --timeout 600

# Export verified tasks into a Harbor 1.3 dataset bundle
harbor-foundry pack enterprise-v1 /path/to/task-a /path/to/task-b --org rlfoundry
```

---

## Environment Variables

| Variable | Description |
| :--- | :--- |
| `RLF_HOME` | Optional directory for `state/`, `build/`, and `dist/` artifacts when invoked via `uvx` or `pipx` (defaults to current working directory outside a source checkout). |
| `RLF_FORBID_TERMS` | Comma-separated list of case-insensitive tokens blocked by Gate 10 and scrubbed from recipes/dossiers (e.g. `client-alpha,project-aurora`). |
| `RLF_DENY_PATHS` | Comma-separated path substrings blocked by `rlf mine` / `rlf dossier` unless `--allow-donor` is passed. |
| `RLF_DENY_REMOTES` | Comma-separated Git remote substrings blocked by `rlf mine` / `rlf dossier` unless `--allow-donor` is passed. |
| `RLF_HARBOR_PYTHON` | Optional path to the Python interpreter inside a `harbor` virtualenv for Gate 11 native schema validation (auto-discovered via `PATH` or `~/.local/share/uv/tools/harbor/bin/python`). |

---

## Repository Layout

```text
harbor-foundry-cli/
├── action.yml                  # GitHub Actions Marketplace composite action
├── pyproject.toml              # Zero-dependency PyPI packaging (`harbor-foundry` / `rlf`)
├── bin/rlf                     # Source-checkout CLI wrapper
├── rl_foundry/
│   ├── cli.py                  # Console-script entrypoint (`rl_foundry.cli:main`)
│   ├── config.py               # Harbor 1.3 constants, secret regexes, and NDA/IP firewall rules
│   ├── linter.py               # 12-gate static, STCG, secret, anti-hint, and native Harbor validator
│   ├── verifier.py             # 3-phase --network none Podman/Docker verifier & SHA-256 certifier
│   ├── calibrator.py           # Blind /app workspace extractor, Pass@k runner, and SFT patch harvester
│   ├── packager.py             # Tamper-checked Harbor 0.20+ dataset.toml, metric.py, and tarball exporter
│   ├── miner.py                # Git history bugfix scorer with input donor firewall
│   ├── recipes.py              # Code-free structural failure-mode extractor
│   ├── dossier.py              # Anonymized diff analyzer and clean-room authoring brief builder
│   └── db.py                   # SQLite WAL funnel state store
├── tasks/_template/            # Minimal Harbor 1.3 task layout example (SQLite webhook idempotency race)
└── tests/test_pipeline.py      # Unit tests covering gates, firewall overrides, packager tamper checks, and calibration guards
```

---

## Design Decisions & Trade-offs

The linter catches layout and prompt errors before a container build. Only an executable verifier can establish the reward contract. The packager binds certification to a digest of the task tree, so even a small edit incurs another verification run. Blind calibration separates agent-visible files from evaluator inputs and pays for a fresh verification of each candidate.

## Reproducible verification

Run from the repository root. [Source revision `1d7863b`](https://github.com/sh00r3k/harbor-foundry-cli/tree/1d7863b0f5abfbfae774474e03339b00353e214f) · [CI recipe](.github/workflows/ci.yml) · [Passing run](https://github.com/sh00r3k/harbor-foundry-cli/actions/runs/47220600096)

| Check | Command | Expected result |
| --- | --- | --- |
| CLI regression suite (Python 3.12 in CI) | `python3 -m unittest discover -s tests -v` | 10 tests |
| Template layout (no container) | `./bin/rlf lint tasks/_template --allow-minimal` | Minimal template passes |

## License

Released under the [MIT License](./LICENSE).
