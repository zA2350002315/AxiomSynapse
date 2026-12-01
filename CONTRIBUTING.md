# Contributing

## Development setup

Use Python 3.11 or newer and Node.js 20 or newer.

```bash
python -m venv .venv
python -m pip install --require-hashes -r requirements-lock.txt
python -m pip install --no-deps -e .
cd frontend
npm ci
```

Run checks from the repository root:

```bash
python -m pytest -q
cd frontend
npm run typecheck
npm run build
node --test tests/*.test.mjs
```

## Pull requests

- Keep changes focused and describe user-visible behavior and limitations.
- Add or update tests for behavior changes and documentation for changed setup or configuration.
- Do not include credentials, private logs, customer data, or generated runtime state.
- Use the checked-in Python lock file and npm lock file when reproducing CI failures.

## Fixture data

Read [the fixture data notes](./docs/fixtures.md) before changing snapshots or replay examples. New fixtures must be synthetic or explicitly cleared for public distribution.
