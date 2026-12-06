# Security policy for harbor-foundry-cli

## Threat model

Inputs include donor histories, Dockerfiles, candidate patches and verifier scripts. The miner's deny rules reduce accidental disclosure of restricted source. Use only authorized histories and review exported prompts and archives before distribution.

Building a task executes its build instructions. Use a disposable builder without host credentials. During verification the runtime disables networking and mounts tests read-only. Keep external agent credentials and the container socket out of task mounts. A task digest detects changes after certification. Trust in that certificate still depends on control of the verifier host and its state directory.

## Reporting a vulnerability

Email [sh00r3k@gmail.com](mailto:sh00r3k@gmail.com) with the affected revision, the boundary crossed, the observed impact and a minimal example using synthetic data. Keep identifying records and credentials out of the report. Coordinate disclosure privately while the maintainer evaluates a fix.
