"""0050 分批進場提醒：依距離一年高點的跌幅判斷，顯示於每一頁上方。唯讀。

2014 年以來，回檔 10% 以上買進並持有一年，約 93%～100% 為正報酬；任何一天買進約 80%。
月線上／下買進的後續報酬幾乎沒有差別，因此不採用月線。
"""
import pandas as pd
import streamlit as st

ENTRY_DROP = -0.10  # 可以分批
DEEP_DROP = -0.20   # 可以加碼
HIGH_WINDOW = 250   # 約一年交易日


def entry_reminder(frame):
    """frame：含 Open/Close 的 0050 還原日線。回傳 (等級, 文字)；資料不足回傳 None。"""
    frame = frame[['Open', 'Close']].dropna()
    if len(frame) < HIGH_WINDOW:
        return None
    close = float(frame['Close'].iloc[-1])
    drop = round(close / float(frame['Close'].tail(HIGH_WINDOW).max()) - 1, 4)
    detail = f'0050 收 {close:.2f}（{frame.index[-1]:%m/%d}），距一年高點 {drop:+.1%}'
    if drop > ENTRY_DROP:
        return 'none', f'{detail}，尚未到分批進場區（回檔 10%）。'
    candle = '收黑，符合「買黑」' if close < float(frame['Open'].iloc[-1]) else '沒有收黑，可等收黑再買'
    if drop <= DEEP_DROP:
        return 'deep', f'🟢 0050 可以進場（深度回檔，可加碼）｜{detail}｜最近一日{candle}。請分批買，仍可能續跌。'
    return 'entry', f'🟢 0050 可以分批進場｜{detail}｜最近一日{candle}。請分批買，仍可能續跌。'


@st.cache_data(ttl=1800, show_spinner=False)
def _load():
    import yfinance as yf
    frame = yf.download('0050.TW', period='2y', auto_adjust=True, progress=False)
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    if frame.empty:
        raise ValueError('沒有 0050 行情')  # 失敗不進快取，下次重試
    return frame


def render_entry_reminder():
    """提醒失敗不可影響主功能。"""
    try:
        result = entry_reminder(_load())
    except Exception:
        return
    if result:
        level, text = result
        (st.caption if level == 'none' else st.success)(text)
