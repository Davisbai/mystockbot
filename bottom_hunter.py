"""大盤低點獵手：依「周英自在說」非理性下殺框架（均線回測／台積電補跌／時間循環）做分批佈局參考。

僅供參考，不下單、不修改任何清單。
"""
import datetime

import pandas as pd
import streamlit as st

MA_2Y = 480   # 約兩年交易日
MA_5Y = 1200  # 約五年交易日
CYCLE_TARGET = datetime.date(2027, 4, 30)  # 講者推估轉折月份（2027/4）


def compute_levels(close):
    """回傳最新價、兩年線、五年線與距離(%)。close: 收盤價 Series。"""
    close = close.dropna()
    last = float(close.iloc[-1])
    ma2 = float(close.rolling(MA_2Y).mean().iloc[-1]) if len(close) >= MA_2Y else None
    ma5 = float(close.rolling(MA_5Y).mean().iloc[-1]) if len(close) >= MA_5Y else None
    dist = lambda m: None if m is None else (last / m - 1) * 100
    return {"last": last, "ma2": ma2, "ma5": ma5, "dist2": dist(ma2), "dist5": dist(ma5),
            "high": float(close.max()), "drawdown": (last / float(close.max()) - 1) * 100}


def tsmc_capitulation(tsmc_close, index_close, lookback=20):
    """台積電補跌：近 lookback 日台積電跌幅 > 大盤跌幅，且自高點回落 ≥ 15%。"""
    t, i = tsmc_close.dropna(), index_close.dropna()
    t_ret = (t.iloc[-1] / t.iloc[-lookback - 1] - 1) * 100
    i_ret = (i.iloc[-1] / i.iloc[-lookback - 1] - 1) * 100
    t_dd = (t.iloc[-1] / t.max() - 1) * 100
    return {"tsmc_ret": t_ret, "index_ret": i_ret, "tsmc_dd": t_dd,
            "triggered": t_ret < i_ret and t_dd <= -15}


def build_plan(capital, levels, tsmc_triggered, weights=(0.3, 0.3, 0.3, 0.1)):
    """四批計畫：兩年線、台積電補跌、五年線、預備金。"""
    w1, w2, w3, w4 = weights
    near = lambda d: d is not None and d <= 2  # 距均線 2% 內視為到達
    rows = [
        ("第 1 批｜觸及兩年線", levels["ma2"], w1, near(levels["dist2"])),
        ("第 2 批｜台積電補跌（非理性末段）", None, w2, tsmc_triggered),
        ("第 3 批｜回測五年線", levels["ma5"], w3, near(levels["dist5"])),
        ("第 4 批｜預備金（意外／續跌）", None, w4, False),
    ]
    return pd.DataFrame([{
        "批次": name, "參考點位": None if lv is None else round(lv), "資金比例": f"{w:.0%}",
        "金額": round(capital * w), "條件達成": "✅" if ok else "⏳",
    } for name, lv, w, ok in rows])


def _fetch(ticker, years=6):
    import yfinance as yf
    df = yf.download(ticker, period=f"{years}y", progress=False, auto_adjust=False)
    close = df["Close"]
    if isinstance(close, pd.DataFrame):
        close = close.iloc[:, 0]
    return close.dropna(), df


@st.cache_data(ttl=300, show_spinner=False)
def _load():
    idx, idx_df = _fetch("^TWII")
    tsmc, _ = _fetch("2330.TW")
    return idx, idx_df, tsmc


def render_bottom_hunter():
    st.header("🪤 大盤低點獵手｜非理性下殺分批計畫")
    st.caption("框架來源：周英自在說〈非理性下殺，台股低點在哪裡?〉（2026-12-15）。歷史機率與時間循環為講者經驗值，未經驗證；僅供參考，非投資建議。")
    try:
        idx, idx_df, tsmc = _load()
    except Exception as exc:  # 網路或資料源失敗
        st.error(f"讀取行情失敗：{exc}")
        return
    if len(idx) < MA_2Y + 1 or len(tsmc) < 22:
        st.warning("歷史資料不足，無法計算兩年線／五年線。")
        return

    lv = compute_levels(idx)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("加權指數", f"{lv['last']:,.0f}", f"自高點 {lv['drawdown']:.1f}%")
    c2.metric("兩年線", f"{lv['ma2']:,.0f}" if lv["ma2"] else "—",
              f"距離 {lv['dist2']:+.1f}%" if lv["dist2"] is not None else None)
    c3.metric("五年線", f"{lv['ma5']:,.0f}" if lv["ma5"] else "—",
              f"距離 {lv['dist5']:+.1f}%" if lv["dist5"] is not None else None)
    days = (CYCLE_TARGET - datetime.date.today()).days
    c4.metric("距推估轉折（2027/4）", f"{days} 天" if days > 0 else "已過")

    st.subheader("① 台積電補跌訊號（恐懼戰勝理智）")
    tc = tsmc_capitulation(tsmc, idx)
    st.write(f"近 20 日：台積電 {tc['tsmc_ret']:+.1f}%｜大盤 {tc['index_ret']:+.1f}%｜台積電自高點 {tc['tsmc_dd']:.1f}%")
    (st.error if tc["triggered"] else st.info)(
        "🔥 台積電補跌成立：可能進入非理性殺盤末段" if tc["triggered"] else "台積電尚未明顯補跌（條件：跌幅大於大盤且自高點回落 ≥15%）")

    st.subheader("② 今日 K 棒（買黑賣紅）")
    o, c = float(idx_df["Open"].squeeze().iloc[-1]), float(idx_df["Close"].squeeze().iloc[-1])
    st.write("🟢 今日收黑：符合分批買進時機" if c < o else "🔴 今日收紅：不追價，等收黑再進")

    st.subheader("③ 分批佈局計畫")
    capital = st.number_input("本波預計投入資金（元）", min_value=0, value=1_000_000, step=100_000)
    st.dataframe(build_plan(capital, lv, tc["triggered"]), use_container_width=True, hide_index=True)
    st.markdown("- **價值型**：依條件分批，不一次重壓。\n"
                "- **短線／槓桿 ETF**：部位比平常更小，等待比選股重要。\n"
                "- 過程中會有反彈，不追反彈；時間循環只當耐心提醒，不當買點。")

    chart = pd.DataFrame({"加權指數": idx, "兩年線": idx.rolling(MA_2Y).mean(),
                          "五年線": idx.rolling(MA_5Y).mean()}).dropna(subset=["兩年線"])
    st.line_chart(chart.tail(750))


def market_banner_text(levels, tsmc_triggered, is_black):
    """單股診斷用的一行大盤提醒；回傳 (文字, 是否警示)。"""
    fmt = lambda d: "—" if d is None else f"{d:+.1f}%"
    danger = tsmc_triggered or (levels["dist2"] is not None and levels["dist2"] <= 2)
    text = (f"🪤 大盤：距兩年線 {fmt(levels['dist2'])}｜距五年線 {fmt(levels['dist5'])}｜"
            f"台積電補跌：{'成立' if tsmc_triggered else '未成立'}｜今日{'收黑' if is_black else '收紅'} → ")
    text += "非理性區，部位減半、分批進場" if danger else "若此股訊號偏多，建議分批、控制部位"
    return text, danger


def render_market_banner():
    """顯示於單股診斷上方；不影響 TD/RL 判定。失敗時靜默略過。"""
    try:
        idx, idx_df, tsmc = _load()
        if len(idx) < MA_2Y + 1:
            return
        o, c = float(idx_df["Open"].squeeze().iloc[-1]), float(idx_df["Close"].squeeze().iloc[-1])
        text, danger = market_banner_text(compute_levels(idx), tsmc_capitulation(tsmc, idx)["triggered"], c < o)
        (st.error if danger else st.info)(text)
    except Exception:
        return
