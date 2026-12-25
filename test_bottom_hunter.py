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
