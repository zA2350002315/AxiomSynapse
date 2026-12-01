# Public regression fixtures

The repository's existing sample snapshots and replays are retained as public regression fixtures in their historical locations:

- `data/snapshots/` — 50 tracked snapshot files at the reviewed `HEAD`.
- `data/replays/` — 3 tracked replay examples at the reviewed `HEAD`.

The review scanned those 53 files for common API-token and private-key formats, email addresses, and Chinese mobile-number patterns. It found no matches. This is a heuristic scan, not a guarantee that the files contain no personal, confidential, or third-party material.

Do not add production snapshots or real user sessions. New fixtures must use synthetic data or have explicit approval for public distribution. Docker builds exclude `data/` except for plugin source files.
