# How to contribute

Thank you for wanting to improve DLLM! This document explains how to send changes and under which conditions.

## License of contributions

DLLM is free software under the **GNU AGPL-3.0-or-later** with the additional attribution terms described in
[`NOTICE`](NOTICE). By contributing:

- Your contribution is published under **that same license**. There is no copyright assignment and no CLA: **you keep
  the authorship** of what you write, just as the creator of the project keeps theirs.
- Since no single person holds all the rights, **nobody can close the project or change its license alone**: DLLM will
  stay free whoever continues it.
- You must keep the copyright notices, the `SPDX` headers and the `NOTICE` file intact.

### DCO sign-off (mandatory)

We use the [Developer Certificate of Origin 1.1](https://developercertificate.org/). By signing a commit you certify,
in short, that you have the right to submit that code and that you agree to it being published under the project's
license. Sign by adding `-s` when committing:

```bash
git commit -s -m "Describe the change"
# adds the line: Signed-off-by: Your Name <you@example.com>
```

Commits without `Signed-off-by`, or code copied from projects with incompatible licenses, are not accepted.

## Workflow

1. Open an *issue* describing the problem or proposal before big changes.
2. Create a branch from `main`, make your changes and open a *pull request* to `main`.
3. PR requirements:
   - `python scripts/run_tests.py` green (the whole suite, in parallel; `--fast` to iterate), run locally (there is no automatic CI).
   - New tests for the new behavior.
   - Documentation updated in the same PR: `README.md`, the affected document in `docs/` and the `[Unreleased]` section of `CHANGELOG.md`.
   - New code files start with the header:
     ```python
     # SPDX-License-Identifier: AGPL-3.0-or-later
     # Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
     ```
   - Add yourself to [`AUTHORS.md`](AUTHORS.md).

## Technical rules

- `dllm/` uses **only the Python standard library** (Python >= 3.9): no external dependencies.
- Security first: nothing listens outside loopback without authentication; `rpc-server` is never exposed.
- Code, messages and documentation are written in **English**, clear and with the action to take. Spanish is only the downloadable interface translation.
- More details in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Security

Do not publish vulnerabilities in *issues*: contact the repository owner directly (see [docs/SECURITY.md](docs/SECURITY.md)).
