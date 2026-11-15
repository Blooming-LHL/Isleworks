# Isleworks workspace

- Canonical project root: `/Users/lhl/Projects/Isleworks`.
- `/Users/lhl/AlongSite` is a separate project. Do not edit it for Isleworks work.
- Current implementation follows the v0.3 intraday rules. The v0.1 format remains readable for historical SQLite archives (facts, snapshots, hashes, and statistics only); never create, resume, replay, or request model decisions/reviews for v0.1, and never silently upgrade an old archive.
- Use Python 3.11 or newer. Core runtime is standard-library-only.
- Run tests with `PYTHONPATH=src python3.11 -m unittest discover -s tests/isleworks`.
- Fish balances and prices use integer millifish (1000 units = 1 fish).
- Keep economic mutations inside the engine ledger, never in agents or model outputs.
- Never make paid model calls or publish to GitHub without explicit user authority.
- Never put model keys in code, committed configuration, logs, or documentation.
- Repository documentation starts at [docs/index.md](docs/index.md).
- Execution plans belong in `docs/exec-plans/active/` while in progress; archive finished implementation batches in `docs/exec-plans/completed/` and track unresolved follow-ups in `docs/exec-plans/tech-debt-tracker.md`.
