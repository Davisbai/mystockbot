import pandas as pd
from bottom_hunter import compute_levels, tsmc_capitulation, build_plan

def test_levels_and_plan():
    s = pd.Series(range(1, 1301), dtype=float)
    lv = compute_levels(s)
    assert round(lv["ma2"]) == round(s.tail(480).mean())
    assert lv["ma5"] is not None and lv["dist2"] > 0
    plan = build_plan(1_000_000, lv, False)
    assert plan["金額"].sum() == 1_000_000 and len(plan) == 4

def test_tsmc_capitulation():
    idx = pd.Series([100.0] * 30)
    tsmc = pd.Series([100.0] * 10 + [80.0] * 20)
    tsmc.iloc[-1] = 70
    assert tsmc_capitulation(tsmc, idx)["triggered"]


def test_market_banner_text():
    from bottom_hunter import market_banner_text
    t, d = market_banner_text({"dist2": 1.0, "dist5": 10.0}, False, True)
    assert d and "部位減半" in t and "收黑" in t
    t, d = market_banner_text({"dist2": 8.0, "dist5": None}, False, False)
    assert not d and "—" in t
