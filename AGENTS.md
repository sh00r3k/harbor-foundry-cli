# Working on harbor-foundry-cli

Use `bin/rlf` or `python3 -m rl_foundry.cli` (`harbor-foundry` / `rlf` in `[project.scripts]`) as the public entry point. Keep the stdlib-only path usable without the optional Harbor SDK, and keep `action.yml` free of direct `${{ inputs.* }}` shell interpolation. Changes to `rl_foundry/linter.py` should include both an accepted task and a failing fixture in `tests/test_pipeline.py`.

Preserve the digest contract between `verifier.py` and `packager.py`. Edits after verification must invalidate the certificate. Keep tests and reference patches outside the candidate workspace during calibration.

Run the CI checks with Python 3.12 and Ruff 0.17.5:

```sh
python3 -m compileall -q bin/rlf rl_foundry tests tasks/_template
python3 -m ruff check --target-version py312 --select E9,F63,F7,F82 bin/rlf rl_foundry tests tasks/_template
python3 -m unittest discover -s tests -v
python3 -m rl_foundry.cli lint tasks/_template --allow-minimal
```
