"""Checks for the logic that must not silently break. No network, no database."""
from datetime import date, datetime, timedelta, timezone

import numpy as np

from app.agents import verify_draft
from app.analytics import (adj_ret, adjusted_closes, announcement_weight, chain_returns, is_event, session_for,
                           stock_stats)
from app.news import Linker, aliases_for, clean_name
from app.nse import parse_message

IST = timezone(timedelta(hours=5, minutes=30))


def series(n=80, seed=1):
    rng = np.random.default_rng(seed)
    m = rng.normal(0, 0.01, n)
    r = 1.1 * m + rng.normal(0, 0.01, n)
    v = rng.uniform(9e5, 1.1e6, n)
    return r, m, v


def test_quiet_day_is_not_an_event():
    r, m, v = series()
    r[-1], m[-1] = 0.004, 0.003
    assert not is_event(stock_stats(r, m, v))


def test_idiosyncratic_spike_is_an_event():
    r, m, v = series()
    r[-1], m[-1], v[-1] = 0.08, 0.001, 4e6
    s = stock_stats(r, m, v)
    assert is_event(s) and s["z"] > 2.5 and s["vol_ratio"] > 3


def test_market_wide_move_is_not_idiosyncratic():
    r, m, v = series()
    m[-1] = 0.03
    r[-1] = 1.1 * 0.03 + 0.002              # stock just followed its beta
    v[-1] = 3e6
    assert abs(stock_stats(r, m, v)["z"]) < 2.5


def test_bonus_is_not_a_crash_once_adjusted():
    # 1:1 bonus: raw close halves. With NSE's adjustment factor 0.5 the return is ~0.
    assert adj_ret(500, 1000) == -0.5
    assert abs(adj_ret(502, 1000, factor=0.5)) < 0.01
    closes = adjusted_closes([(date(2026, 1, 1), 1000, 990), (date(2026, 1, 2), 502, 1000)], {date(2026, 1, 2): 0.5})
    assert abs(closes[0] - 1000 * 0.5) < 1      # history rescaled, no fake -50% drop


def test_returns_bridge_holes_in_nse_data():
    # 2023 is missing: the first 2024 bar's prev_close is 29-Dec-2023, a day we never stored.
    rows = [(date(2022, 12, 30), 100, 99), (date(2024, 1, 1), 150, 148), (date(2024, 1, 2), 153, 150)]
    rets = chain_returns(rows, {})
    assert abs(rets[0] - 0.5) < 1e-9          # the whole hole's move, not just the last day of 2023
    assert abs(rets[1] - 0.02) < 1e-9
    # a 1:1 bonus inside the hole is still applied
    assert abs(chain_returns(rows[:2], {date(2023, 6, 1): 0.5})[0] - 2.0) < 1e-9


def test_session_alignment():
    days = [date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23)]
    after_close_friday = datetime(2026, 11, 20, 17, 16, tzinfo=IST)
    assert session_for(after_close_friday, days) == date(2026, 11, 23)      # weekend -> Monday
    assert session_for(datetime(2026, 11, 20, 8, 0, tzinfo=IST), days) == date(2026, 11, 20)
    assert session_for(datetime(2026, 11, 22, 10, 0, tzinfo=IST), days) == date(2026, 11, 23)


def test_announcement_weights():
    assert announcement_weight("Financial Results") == 1.0
    assert announcement_weight("Analysts/Institutional Investor Meet/Con. Call Updates") == 0.2
    assert announcement_weight("General Updates") == 0.6


def test_linker_prefers_full_names_and_skips_generic_words():
    assert clean_name("HDFC Bank Ltd.") == "HDFC Bank"
    linker = Linker([("HDFCBANK", aliases_for("HDFCBANK", "HDFC Bank Ltd.")),
                     ("INFY", aliases_for("INFY", "Infosys Ltd.")),
                     ("BANKINDIA", aliases_for("BANKINDIA", "Bank of India"))])
    assert linker.find("HDFC Bank shares rise after results") == {"HDFCBANK": "name"}
    assert linker.find("infosys wins large deal") == {"INFY": "name"}
    assert linker.find("Indian banks rally as bond yields ease") == {}


def test_verifier_rejects_unknown_ids_invented_numbers_and_advice():
    evidence = [{"id": "E1", "title": "Company reports 18.5% profit growth", "published_at": "20 Nov 2026"}]
    facts = "INFY moved +3.21% on 2026-11-20."
    good = {"headline": "INFY rose 3.21% alongside results.", "drivers": [{"claim": "Profit grew 18.5%.", "evidence_ids": ["E1"]}]}
    assert verify_draft(good, evidence, facts) == []
    bad = {"headline": "INFY rose 7.4%; buy now.", "drivers": [{"claim": "Orders", "evidence_ids": ["E9"]}]}
    errors = " ".join(verify_draft(bad, evidence, facts))
    assert "E9" in errors and "7.4" in errors and "Advice" in errors


def test_mcp_parses_sse_and_plain_json():
    sse = 'event:message\ndata:{"jsonrpc":"2.0","id":3,"result":{"content":[]}}\n\n'
    assert parse_message(sse)["id"] == 3
    assert parse_message('{"jsonrpc":"2.0","id":1,"result":{}}')["id"] == 1


def test_intraday_timing_tells_before_from_after():
    from app.analytics import UNRESOLVED, intraday_timing
    t = lambda h, m: datetime(2026, 11, 23, h, m, tzinfo=IST)   # noqa: E731
    path = [(t(9, 20), 0.001), (t(11, 0), 0.002), (t(11, 5), 0.06), (t(15, 30), 0.08)]
    assert intraday_timing(t(10, 58), path, 0.08)[1] == 1.0      # news at 10:58, the jump came after: plausible cause
    assert intraday_timing(t(14, 0), path, 0.08)[1] == 0.3       # news at 14:00, move already done: weak
    assert intraday_timing(t(9, 16), path, 0.08) == (UNRESOLVED, 1.0)   # before the first snapshot


def test_admin_token_and_rate_limit():
    import pytest
    from fastapi import HTTPException
    from starlette.requests import Request

    from app import main

    def req(token=None, ip="1.2.3.4"):
        headers = [(b"x-forwarded-for", ip.encode())] + ([(b"x-admin-token", token.encode())] if token else [])
        return Request({"type": "http", "headers": headers, "client": ("127.0.0.1", 1)})

    old = main.settings.admin_token
    main.settings.admin_token = "secret"
    try:
        assert main.is_admin(req("secret")) and not main.is_admin(req("wrong")) and not main.is_admin(req())
        for _ in range(2):
            main.rate_limit(req(ip="9.9.9.9"), "test", 2, 60)
        with pytest.raises(HTTPException) as e:
            main.rate_limit(req(ip="9.9.9.9"), "test", 2, 60)
        assert e.value.status_code == 429
        main.rate_limit(req("secret", ip="9.9.9.9"), "test", 2, 60)      # admin is never limited
    finally:
        main.settings.admin_token = old
