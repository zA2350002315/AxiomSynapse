import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.security import limits


def _configure(monkeypatch, tmp_path, daily_limit=100):
    monkeypatch.setenv("SA_LEDGER_DB", str(tmp_path / "ledger.db"))
    monkeypatch.setattr(
        limits,
        "get_config",
        lambda: SimpleNamespace(security=SimpleNamespace(
            daily_token_limit=daily_limit, max_concurrent_llm_requests=0),
            storage=SimpleNamespace(ledger_db=str(tmp_path / "ledger.db"))),
    )


def test_daily_reservations_are_atomic_under_concurrent_requests(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, daily_limit=100)

    def reserve(_):
        try:
            return limits.reserve_daily_token_usage("owner", 60)
        except limits.DailyTokenLimitExceeded:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        reservations = list(pool.map(reserve, range(8)))

    assert sum(reservation is not None for reservation in reservations) == 1


def test_settlement_replaces_reservation_with_actual_usage(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, daily_limit=100)
    reservation = limits.reserve_daily_token_usage("owner", 60)

    assert limits.record_daily_token_usage(
        "owner", {"total_tokens": 20}, reservation_id=reservation)
    limits.check_daily_token_limit("owner")
    with pytest.raises(limits.DailyTokenLimitExceeded):
        limits.reserve_daily_token_usage("owner", 81)


def test_missing_provider_usage_blocks_owner_and_settles_reservation(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    reservation = limits.reserve_daily_token_usage("owner", 60)

    assert not limits.record_daily_token_usage("owner", {}, reservation_id=reservation)
    with pytest.raises(limits.DailyTokenLimitExceeded):
        limits.check_daily_token_limit("owner")


def test_unknown_output_limit_reserves_remaining_daily_quota(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, daily_limit=100)
    reservation = limits.reserve_daily_token_usage("owner", None)

    with pytest.raises(limits.DailyTokenLimitExceeded):
        limits.reserve_daily_token_usage("owner", 1)
    limits.release_daily_token_reservation(reservation)
    assert limits.reserve_daily_token_usage("owner", 100)


def test_existing_daily_usage_survives_reserved_token_schema_migration(monkeypatch, tmp_path):
    db_path = tmp_path / "ledger.db"
    _configure(monkeypatch, tmp_path, daily_limit=100)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE daily_token_usage (usage_date TEXT NOT NULL, owner_id TEXT NOT NULL, "
            "total_tokens INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (usage_date, owner_id))")
        day = limits.datetime.now(limits.timezone.utc).date().isoformat()
        connection.execute(
            "INSERT INTO daily_token_usage (usage_date, owner_id, total_tokens) VALUES (?, ?, ?)",
            (day, "owner", 25))

    with pytest.raises(limits.DailyTokenLimitExceeded):
        limits.reserve_daily_token_usage("owner", 76)
    assert limits.reserve_daily_token_usage("owner", 75)


def test_llm_wrapper_reserves_before_call_and_settles_actual_usage(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, daily_limit=1000)

    async def provider_call():
        with sqlite3.connect(tmp_path / "ledger.db") as connection:
            reserved = connection.execute(
                "SELECT reserved_tokens FROM daily_token_usage WHERE owner_id='owner'"
            ).fetchone()[0]
        assert reserved > 0
        return SimpleNamespace(usage={"total_tokens": 12})

    from synapse_agent.llm import _call_with_limits

    result = asyncio.run(_call_with_limits(
        "owner", provider_call, [{"role": "user", "content": "hello"}],
        {"max_tokens": 20}))

    assert result.usage["total_tokens"] == 12
    with sqlite3.connect(tmp_path / "ledger.db") as connection:
        total, reserved = connection.execute(
            "SELECT total_tokens, reserved_tokens FROM daily_token_usage WHERE owner_id='owner'"
        ).fetchone()
    assert (total, reserved) == (12, 0)


def test_llm_wrapper_releases_reservation_when_provider_call_fails(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, daily_limit=1000)

    async def provider_call():
        raise RuntimeError("provider unavailable")

    from synapse_agent.llm import _call_with_limits

    with pytest.raises(RuntimeError, match="provider unavailable"):
        asyncio.run(_call_with_limits(
            "owner", provider_call, [{"role": "user", "content": "hello"}],
            {"max_tokens": 20}))

    with sqlite3.connect(tmp_path / "ledger.db") as connection:
        reserved = connection.execute(
            "SELECT reserved_tokens FROM daily_token_usage WHERE owner_id='owner'"
        ).fetchone()[0]
    assert reserved == 0
