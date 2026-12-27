import streamlit as st
st.set_page_config(page_title="台股獵手 v2.1 - TD/RL 專業版", page_icon="🎯", layout="wide")

import importlib
import logging
import hashlib
import pandas as pd
import numpy as np
import datetime
import yfinance as yf
import twstock
import re
import json
import tempfile
import time
from pathlib import Path
try:
    import app_support
    support_exports = ('performance_rows', 'observed_holding', 'sync_watchlist',
                       'tracking_report', 'normalize_decision', 'load_current_core', 'backtest_history_view')
    support_source = hashlib.sha256(Path(__file__).resolve().with_name('app_support.py').read_bytes()).hexdigest()
    # Streamlit may rerun the new entrypoint while sibling modules remain in
    # sys.modules from before deployment. Reload only an incompatible helper.
    if (getattr(app_support, 'APP_SUPPORT_API_VERSION', None) != 2 or
            getattr(app_support, 'APP_SUPPORT_SOURCE_SHA256', None) != support_source or
            any(not callable(getattr(app_support, name, None)) for name in support_exports)):
        importlib.invalidate_caches()
        app_support = importlib.reload(app_support)
    if (getattr(app_support, 'APP_SUPPORT_API_VERSION', None) != 2 or
            getattr(app_support, 'APP_SUPPORT_SOURCE_SHA256', None) != support_source or
            any(not callable(getattr(app_support, name, None)) for name in support_exports)):
        raise ImportError('app_support API is incomplete after reload')
    from app_support import performance_rows, observed_holding, sync_watchlist, tracking_report, normalize_decision, load_current_core, backtest_history_view
except (ImportError, SyntaxError, OSError):
    logging.exception('Unable to load the app_support interface')
    st.error("啟動所需的 app_support.py 版本不完整或無法載入。請整套更新 repository，並在 Streamlit Cloud 的 Manage app 選擇 Reboot app；若仍失敗，請查看服務日誌。")
    st.stop()

yf.set_tz_cache_location(str(Path(tempfile.gettempdir()) / "py-yfinance"))
# ⚠️ 確保 STOCK_GOD.py 在同目錄下
try:
    core, CORE_RUNTIME_FINGERPRINT = load_current_core()
    from STOCK_GOD import (
        TaiwanStockTradingSystem,
        AdvancedQuantEngine,
        YahooMarketScanner,
        load_watchlist,
        save_watchlist,  # 🌟 新增導入 save_watchlist 以支援自動收錄功能
        STOCK_MAP,
        TDRLDecisionEngine,
        resolve_td_rl_strategy as core_resolve_td_rl_strategy,
    )
    # Bind these only after dependency refresh, so the UI and core use the same inputs.
    from strategy_config import TRAINING_START_DATE, MODEL_VERSION
    from entry_notifications import load_entry_candidates, entry_notice
    from daily_signal_reports import CATEGORIES, list_report_dates, load_daily_report
    from swing_strategy import evaluate_swing
except (ImportError, SyntaxError, OSError):
    logging.exception('Unable to load a matching STOCK_GOD runtime')
    st.error("核心 STOCK_GOD.py 與相依檔案版本不一致或無法載入，已停止分析。請整套更新 repository 並 Reboot app；詳細原因請查看服務日誌。")
    st.stop()

APP_CACHE_REVISION = 'core-runtime-sync-v3-' + CORE_RUNTIME_FINGERPRINT

# ==========================================
# 🎨 網頁基本設定與 CSS 樣式
# ==========================================
# 自定義 CSS 強化視覺提醒
st.markdown("""
    <style>
    .stMetric { background-color: #f8f9fa; padding: 15px; border-radius: 12px; border: 1px solid #e9ecef; }
    .stAlert { border-radius: 10px; }
    </style>
    """, unsafe_allow_html=True)

# 共用 STOCK_GOD 的決策引擎，避免網頁與每日掃描使用不同版本。
def resolve_td_rl_strategy(alert, is_held=False, holding=None):
    return normalize_decision(
        core_resolve_td_rl_strategy(alert, is_held=is_held, holding=holding), alert, is_held)


def _apply_tdrl_result(alert, result):
    alert.update({
        "RL可用": bool(result.get("available", False)),
        "TD期待值": round(float(result.get("td_expected_pct", 0.0)), 2),
        "TD樣本支持": int(result.get("td_support", 0)),
        "RL空手策略": str(result.get("flat_action", "HOLD")),
        "RL持有策略": str(result.get("held_action", "HOLD")),
        "RL空手信心": round(float(result.get("flat_confidence", 50.0)), 1),
        "RL持有信心": round(float(result.get("held_confidence", 50.0)), 1),
        "Q買入": round(float(result.get("q_buy_flat", 0.0)), 3),
        "Q空手等待": round(float(result.get("q_hold_flat", 0.0)), 3),
        "Q賣出": round(float(result.get("q_sell_held", 0.0)), 3),
        "Q續抱": round(float(result.get("q_hold_held", 0.0)), 3),
    })
    return alert


def ensure_tdrl_alert(system, ticker, alert):
    """確保 alert 具備 TD/RL 欄位；新版 STOCK_GOD 已有時不重算。"""
    if "RL可用" in alert and "TD期待值" in alert:
        return alert

    try:
        df = system.process_stock(ticker)
        result = TDRLDecisionEngine().fit_predict(df)
        return _apply_tdrl_result(alert, result)
    except Exception as e:
        result = {
            "available": False, "td_expected_pct": 0.0, "td_support": 0,
            "flat_action": "HOLD", "held_action": "HOLD",
            "flat_confidence": 50.0, "held_confidence": 50.0,
            "q_buy_flat": 0.0, "q_hold_flat": 0.0,
            "q_sell_held": 0.0, "q_hold_held": 0.0,
        }
        alert["TD_RL錯誤"] = str(e)
        return _apply_tdrl_result(alert, result)


@st.cache_data(ttl=300, max_entries=32, show_spinner=False)
def cached_analysis(tickers, start_date, market_ticker, model_version, cache_revision):
    system = TaiwanStockTradingSystem(tickers=list(tickers), start_date=start_date)
    system.market_ticker = market_ticker
    summary, alerts, logs = system.run_analysis()
    if system.market_data is None or system.market_data.empty or not alerts:
        raise ValueError("行情資料暫時不可用，請稍後重試。")
    return summary, alerts, logs, system.market_data, getattr(system, 'single_price_frame', None)


@st.cache_data(ttl=300, max_entries=32, show_spinner=False)
def cached_ai_diagnosis(ticker, model_version, cache_revision):
    engine = AdvancedQuantEngine(ticker=ticker)
    if not engine.fetch_data(period="2y"):
        raise ValueError("AI 歷史行情暫時不可用。")
    engine.detect_market_regime()
    engine.apply_triple_barrier()
    probability, regime, available = 0., None, False
    if engine.train_meta_labeling_model():
        latest = engine.data.iloc[-1]
        regime = int(latest['Regime'])
        feat = latest[['Volatility_20', 'Volatility_50', 'Momentum_10', 'Momentum_20', 'Regime']].values.reshape(1, -1)
        probability = float(engine.meta_classifier.predict_proba(feat)[0][1])
        available = True
    return probability, regime, available, engine.validation_metrics


@st.cache_data(ttl=3600, max_entries=128, show_spinner=False)
def cached_fundamentals(ticker):
    return yf.Ticker(ticker).info


def run_system_analysis(system):
    try:
        summary, alerts, logs, market, prices = cached_analysis(tuple(system.tickers), system.start_date, system.market_ticker, MODEL_VERSION, APP_CACHE_REVISION)
        system.market_data = market
        system.single_price_frame = prices
        return summary, alerts, logs
    except Exception as exc:
        st.error(f"行情分析失敗，請稍後重試：{exc}")
        st.stop()


def tdrl_label(decision, is_held=False):
    return {
        "BUY": "🟢 買入",
        "SELL": "🔴 賣出",
        "WATCH": "🟡 關注期待／續抱" if is_held else "🟡 關注期待",
        "IGNORE": "⚪ 不理會",
    }.get(decision, decision)


# ==========================================
# 🧠 前面策略優化欄位的前端判讀工具
#    僅讀取 STOCK_GOD 已輸出的 alert 欄位，不改動核心演算法
# ==========================================
def _flag(alert, key, default=False):
    return bool(alert.get(key, default))

def _num(alert, key, default=0):
    try:
        return float(alert.get(key, default))
    except Exception:
        return default

def get_limitup_structure(alert):
    if _flag(alert, '低位縮量漲停'):
        return '🟢 低位縮量漲停｜籌碼鎖定佳，續航力較強'
    if _flag(alert, '前高放量漲停'):
        return '🔥 前高放量突破｜有效消化套牢賣壓'
    if _flag(alert, '低位放量漲停'):
        return '🟡 低位放量漲停｜分歧較大，等洗盤確認'
    if _flag(alert, '前高縮量漲停'):
        return '🔴 前高縮量漲停｜假突破風險高'
    if _flag(alert, '漲停基因'):
        return '🏹 近期有漲停基因｜等待量價結構確認'
    return '—'

def get_rule7_tags(alert):
    tags = []
    if _flag(alert, '上升趨勢'):
        tags.append('📈 上升趨勢')
    if _flag(alert, '紅肥綠瘦'):
        tags.append('💪 紅肥綠瘦')
    if _flag(alert, '短線資格'):
        tags.append('🆕 短線資格')
    if _flag(alert, '連續小陽'):
        tags.append('🌱 連續小陽')
    if _flag(alert, '連續小陰'):
        tags.append('⚠️ 連續小陰')
    if _flag(alert, '恐慌反轉'):
        tags.append('🔄 恐慌反轉')
    if _flag(alert, '強勢高位'):
        tags.append('🚀 強勢高位')
    if _flag(alert, '高位過熱'):
        tags.append('🔥 高位過熱')
    if _num(alert, '新鮮度分數', 0) >= 15:
        tags.append(f"🆕 新鮮度{int(_num(alert, '新鮮度分數', 0))}")
    return ' / '.join(tags) if tags else '—'

def get_frontend_status(alert, score_threshold=60):
    score = int(alert.get('今日評分', 0))
    raw_score = int(alert.get('個股原始評分', score))
    market_ok = _flag(alert, '大盤安全')
    is_rebel = (not market_ok and raw_score >= 75)

    if _flag(alert, '是否觸發賣出'):
        return '🔴 建議賣出/停損'
    if _flag(alert, '假突破風險') or _flag(alert, '前高縮量漲停'):
        return '🚨 假突破風險'
    if _flag(alert, '高檔背離') or _flag(alert, '乖離過大') or _flag(alert, '高位過熱'):
        return '🚨 高檔過熱/了結'
    if _flag(alert, '漲停低吸'):
        return '🎯 漲停回檔低吸'
    if _flag(alert, '前高放量漲停'):
        return '🔥 前高放量突破'
    if _flag(alert, '低位縮量漲停'):
        return '🟢 低位縮量發動'
    if _flag(alert, '沉寂發動'):
        return '⚡ 沉寂噴發'
    if _flag(alert, '專業起漲'):
        return '🌊 VCP 突破'
    if _flag(alert, '縮量埋伏'):
        return '🥷 縮量埋伏'
    if _flag(alert, '假跌破'):
        return '🛡️ 假摔洗盤'
    if _flag(alert, '恐慌反轉'):
        return '🔄 恐慌反轉觀察'
    if score >= score_threshold and (_flag(alert, '上升趨勢') or _flag(alert, '短線資格') or is_rebel):
        return '🟢 強力買進'
    if score >= score_threshold:
        return '🟡 達分數但濾網不足'
    return '⚪ 觀望'

def is_frontend_watchlist_candidate(alert, ticker):
    score = int(alert.get('今日評分', 0))
    market_ok = _flag(alert, '大盤安全')
    raw_score = int(alert.get('個股原始評分', score))
    is_rebel = (not market_ok and raw_score >= 75)
    pass_trend = _flag(alert, '上升趨勢') or _flag(alert, '漲停低吸') or _flag(alert, '獨立行情') or is_rebel
    pass_short = _flag(alert, '短線資格') or _flag(alert, '漲停基因') or ticker in STOCK_MAP
    blocked = (
        _flag(alert, '是否觸發賣出') or
        _flag(alert, '假突破風險') or
        _flag(alert, '前高縮量漲停') or
        _flag(alert, '高位過熱')
    )
    return score >= 60 and pass_trend and pass_short and not blocked

# ==========================================
# 🗂️ 側邊欄選單
# ==========================================
st.sidebar.title("🎯 台股獵手 v2.1 TD/RL")
st.sidebar.caption(f"模型 {MODEL_VERSION}｜TD/RL 訓練起日 {TRAINING_START_DATE}")
st.sidebar.caption(f"核心執行版本 {CORE_RUNTIME_FINGERPRINT[:12]}")
st.sidebar.markdown("---")

if st.sidebar.button("清除分析快取"):
    cached_analysis.clear()
    cached_ai_diagnosis.clear()
    cached_fundamentals.clear()
    st.session_state.pop('single_diagnosis', None)
    st.sidebar.success("已清除，請再次開始診斷或掃描。")
st.sidebar.caption("行情與模型結果最多暫存 5 分鐘；基本面最多 1 小時。開始診斷或掃描時重新讀取監控清單。")
menu = st.sidebar.radio(
    "請選擇功能:",
    (
        "1. 🚀 執行完整策略掃描",
        "2. 🔎 單股深度診斷",
        "3. 📈 策略回測",
        "4. 🗂️ 歷史追蹤績效",
        "5. 📊 檢查大盤現況",
        "6. 📋 每日訊號清單",
        "7. 📊 Trade Dashboard",
        "8. 🪤 大盤低點獵手",
        "9. ▶️ 每日進出模擬"
    ),
    index=1
)
st.sidebar.markdown("---")
tz = datetime.timezone(datetime.timedelta(hours=8))
st.sidebar.caption(f"📅 系統時間: {datetime.datetime.now(tz).strftime('%Y-%m-%d %H:%M')}")

from etf_reminder import render_entry_reminder
render_entry_reminder()

# ==========================================
# 1️⃣ 執行完整策略掃描
# ==========================================
if menu == "1. 🚀 執行完整策略掃描":
    st.header("🚀 執行完整策略掃描")
    st.write("整合熱門強勢股、固定觀察名單與目前監控清單進行掃描。")
    
    if st.button("開始掃描 (需時約幾十秒)", type="primary"):
        with st.spinner("正在掃描市場與執行演算法..."):
            scanner = YahooMarketScanner()
            hot_stocks = scanner.scan()
            DYNAMIC_MAP = {f"{item['code']}.TW": item['name'] for item in hot_stocks}
            STATIC_YF_MAP = {k: v for k, v in STOCK_MAP.items()}
            
            watchlist = load_watchlist()
            WATCHLIST_MAP = {k: v.get("名稱", "") for k, v in watchlist.items()}
            COMBINED_MAP = {**STATIC_YF_MAP, **DYNAMIC_MAP, **load_entry_candidates(), **WATCHLIST_MAP}
            
            system = TaiwanStockTradingSystem(tickers=list(COMBINED_MAP.keys()), start_date=TRAINING_START_DATE)
            
            summary, alerts, logs = run_system_analysis(system)
            
            st.subheader("🔔 今日交易提示｜TD + 強化學習仲裁")
            alert_data = []
            for stock, alert in alerts.items():
                name = COMBINED_MAP.get(stock, "")
                alert = ensure_tdrl_alert(system, stock, alert)
                alerts[stock] = alert
                is_held = stock in watchlist
                holding = observed_holding(watchlist[stock], alert) if is_held else None
                rl_decision, rl_reason, rl_meta = resolve_td_rl_strategy(alert, is_held=is_held, holding=holding)
                rl_policy = alert.get('RL持有策略' if is_held else 'RL空手策略', 'HOLD')
                rl_confidence = float(rl_meta.get('confidence', 50.0))
                notice = entry_notice(stock, name, alert, rl_decision, rl_reason, rl_meta, is_held)

                alert_data.append({
                    "代碼": stock.replace('.TW', '').replace('.TWO', ''),
                    "名稱": name,
                    "列入監控": "✅" if is_held else "—",
                    "資料日期": alert["日期"],
                    "收盤價": alert['收盤價'],
                    "漲幅%": alert.get('今日漲幅', 0),
                    "今日評分": alert['今日評分'],
                    "TD期待%": alert.get('TD期待值', 0),
                    "RL動作": rl_policy,
                    "Q偏好指數": rl_confidence,
                    "籌碼狀態": alert.get('籌碼資料狀態', 'unavailable'),
                    "模型版本": alert.get('模型版本', MODEL_VERSION),
                    "訓練起日": alert.get('訓練起日', TRAINING_START_DATE),
                    "硬性風控": rl_meta['hard_risk'],
                    "退出風控觸發": rl_meta['exit_filter'],
                    "價格延伸警示": rl_meta['extension_warning'],
                    "模型原判被覆寫": rl_meta['overridden'],
                    "核心資訊完整": rl_meta['schema_compatible'],
                    "狀態樣本數": rl_meta['state_support'],
                    "樣本類型": rl_meta['support_kind'],
                    "Q值": (
                        f"SELL {alert.get('Q賣出', 0):.3f} / HOLD {alert.get('Q續抱', 0):.3f}"
                        if is_held else
                        f"BUY {alert.get('Q買入', 0):.3f} / CASH {alert.get('Q空手等待', 0):.3f}"
                    ),
                    "策略": tdrl_label(rl_decision, is_held),
                    "進場通知層級": notice['level'] if notice else '—',
                    "判斷理由": rl_reason,
                    "量能倍率": alert.get('量能倍率', 0),
                    "漲停量價結構": get_limitup_structure(alert),
                    "七法則標籤": get_rule7_tags(alert),
                })
            
            if alert_data:
                scan_df = pd.DataFrame(alert_data)
                decision_order = {"🟢 買入": 0, "🟡 關注期待／續抱": 1, "🟡 關注期待": 2, "🔴 賣出": 3, "⚪ 不理會": 4}
                scan_df["_排序"] = scan_df["策略"].map(decision_order).fillna(9)
                scan_df = scan_df.sort_values(["_排序", "TD期待%"], ascending=[True, False]).drop(columns=["_排序"])
                st.dataframe(scan_df, use_container_width=True, hide_index=True)
                st.caption("TD期待% 是歷史相似狀態經 TD(0) 折現後的期待值，不是保證報酬；Q偏好指數只反映 Q 值差距與樣本支持度，不是勝率。")
            else:
                st.info("今日無特別訊號。")

# ==========================================
# 2️⃣ 單股深度診斷 (🌟 完美結合 AI 引擎、美股與防追高邏輯)
# ==========================================
elif menu == "2. 🔎 單股深度診斷":
    st.header("🔎 單股深度診斷（快速主判定）")
    
    with st.expander("💡 籌碼與技術型態小百科：如何看懂主力意圖？"):
        st.markdown("""
        **【洗盤階段特徵】**
        * **假跌破 (Fake Break)：** 刻意殺破支撐位（如月線、前低）誘發恐慌賣壓，若能迅速收回即為強勢洗盤。
        * **縮量窒息 (Quiet Wash)：** 股價回檔但量能極降（不到均量60%），代表主力鎖碼未出，僅洗發浮額。
        
        **【準備發動特徵】**
        * **布林極致壓縮 (Squeeze)：** 股價波動縮小到極限，代表多空即將決裂，通常是變盤前兆。
        * **長期沉寂量增 (Quiet Breakout)：** 股價長期低迷（橫盤震幅<10%），今日突然量比急增，是起漲訊號。
        * **均線糾結：** 短中長期均線黏合，股價帶量突破將展開大行情。

        **【前面新增的兩套短線濾網】**
        * **漲停量價結構：** 低位縮量漲停偏強；前高放量突破偏強；低位放量需等洗盤；前高縮量需防假突破。
        * **七法則標籤：** 上升趨勢、紅肥綠瘦、短線資格、新鮮度、連續小陽、恐慌反轉與高位過熱會同步顯示在診斷面板。
        """)

    user_input = st.text_input("請輸入股票代碼或名稱 (例如: 2330, AAPL, 或 台積電)", "2330")
    
    snapshot = st.session_state.get('single_diagnosis')
    if snapshot and (snapshot['revision'] != APP_CACHE_REVISION or
                     snapshot['model_version'] != MODEL_VERSION or
                     time.time() - snapshot['saved_at'] >= 300):
        st.session_state.pop('single_diagnosis', None)
        st.info("上一份診斷已到更新時間，請重新按開始診斷。")

    start_col, refresh_col = st.columns(2)
    with start_col:
        normal_run = st.button("開始診斷", type="primary")
    with refresh_col:
        force_refresh = st.button("🔄 強制更新行情", help="清除 Streamlit 分析快取並重新下載行情、重新執行單股診斷")
    fresh_run = normal_run or force_refresh
    if fresh_run:
        if force_refresh:
            cached_analysis.clear()
            cached_ai_diagnosis.clear()
            cached_fundamentals.clear()
            st.info("已清除分析快取，正在重新下載行情並執行診斷；最新日期仍以 Yahoo Finance 實際回傳為準。")
        st.session_state.pop('single_diagnosis', None)
        user_input = user_input.strip()
        user_upper = user_input.upper()
        ticker = ""
        stock_name = ""
        mkt_ticker = "^TWII"

        # --- 自動辨識邏輯 (支援美股) ---
        if re.match(r'^[A-Z]+$', user_upper):
            ticker = user_upper
            stock_name = ticker
            mkt_ticker = "^GSPC"  # 美股切換大盤
        else:
            try:
                if user_input.isdigit():
                    if user_input in twstock.codes:
                        info = twstock.codes[user_input]
                        ticker = f"{user_input}.TW" if "上市" in info.market else f"{user_input}.TWO"
                        stock_name = info.name
                    else: ticker, stock_name = f"{user_input}.TW", user_input
                else:
                    found = False
                    for code, info in twstock.codes.items():
                        if user_input == info.name:
                            ticker = f"{code}.TW" if "上市" in info.market else f"{code}.TWO"
                            stock_name = info.name
                            found = True; break
                    if not found:
                        for k, v in STOCK_MAP.items():
                            if user_input in v: ticker, stock_name = k, v; found = True; break
                    if not found: st.error(f"❌ 無法辨識「{user_input}」"); st.stop()
            except Exception:
                ticker, stock_name = f"{user_input}.TW", user_input

        with st.spinner("正在取得行情、計算七法則與 TD/RL 主判定…"):
            started = time.perf_counter()
            system = TaiwanStockTradingSystem(tickers=[ticker], start_date=TRAINING_START_DATE)
            system.market_ticker = mkt_ticker
            summary, alerts, logs = run_system_analysis(system)
            if ticker not in alerts or ticker not in summary:
                st.error(f"❌ Yahoo Finance 無法取得 {ticker} 的完整歷史資料。")
                st.stop()
            alerts[ticker] = ensure_tdrl_alert(system, ticker, alerts[ticker])
            watchlist = load_watchlist()
            is_held = ticker in watchlist
            holding = observed_holding(watchlist[ticker], alerts[ticker]) if is_held else None
            decision = resolve_td_rl_strategy(alerts[ticker], is_held=is_held, holding=holding)
            st.session_state.single_diagnosis = {
                'ticker': ticker, 'name': stock_name, 'market_ticker': mkt_ticker,
                'summary': summary, 'alerts': alerts, 'logs': logs,
                'market': system.market_data, 'elapsed': time.perf_counter() - started,
                'price_frame': getattr(system, 'single_price_frame', None),
                'saved_at': time.time(), 'revision': APP_CACHE_REVISION,
                'model_version': MODEL_VERSION,
                'decision': decision, 'is_held': is_held,
            }

    snapshot = st.session_state.get('single_diagnosis')
    if snapshot:
        ticker, stock_name, mkt_ticker = snapshot['ticker'], snapshot['name'], snapshot['market_ticker']
        summary, alerts, logs = snapshot['summary'], snapshot['alerts'], snapshot['logs']
        col_left, col_right = st.columns([3, 1])
        col_left.success(f"✅ 診斷標的： **{stock_name} ({ticker})**")
        col_right.link_button("📈 技術分析", f"https://tw.stock.yahoo.com/quote/{ticker}/technical-analysis")
        try:  # 大盤提醒失敗不可影響單股診斷；舊模組快取時重新載入
            import bottom_hunter as _bh
            if not hasattr(_bh, "render_market_banner"):
                _bh = importlib.reload(_bh)
            _bh.render_market_banner()
        except Exception as _exc:
            st.caption(f"大盤提醒暫時無法顯示：{type(_exc).__name__}")
        st.caption(f"主分析完成耗時 {snapshot['elapsed']:.2f} 秒（可能使用快取）。補充選項沿用此份結果；更新行情請再次開始診斷。")
        with st.expander("補充分析（選用）"):
            st.caption("預設快速診斷包含七法則、技術籌碼、TD/Q-Learning 與風控。下列補充資料不改變主判定。")
            extra_ai = st.checkbox("執行額外 AI 分類驗證", value=False, key='extra_ai')
            extra_fundamentals = st.checkbox("載入基本面資料", value=False, key='extra_fundamentals')
            extra_swing = st.checkbox("查看均線波段策略（獨立訊號與回測）", value=False, key='extra_swing')
        try:
            meta_prob, regime_idx, ai_success, validation = 0.0, None, False, {}
            if extra_ai:
                with st.spinner("執行額外 AI 分類與時序驗證…"):
                    try:
                        meta_prob, regime_idx, ai_success, validation = cached_ai_diagnosis(ticker, MODEL_VERSION, APP_CACHE_REVISION)
                    except Exception as exc:
                        st.caption(f"AI 模型目前無可用結果：{exc}，以下仍顯示規則策略診斷。")
            dividend_yield, book_value, pb_ratio = None, None, None
            if extra_fundamentals:
                with st.spinner("取得基本面補充資料…"):
                    try:
                        info = cached_fundamentals(ticker)
                        raw_yield = info.get('dividendYield')
                        if raw_yield is None:
                            raw_yield = info.get('trailingAnnualDividendYield')
                        if raw_yield is not None:
                            dividend_yield = raw_yield if raw_yield > 1 else raw_yield * 100
                        book_value, pb_ratio = info.get('bookValue'), info.get('priceToBook')
                    except Exception as exc:
                        st.caption(f"基本面資料暫時無法取得：{exc}。")

            # --- 4. 提取進階訊號 ---
            alert = dict(alerts[ticker])
            alerts[ticker] = alert
            stock_logs = logs.get(ticker, [])
            is_held = snapshot['is_held']
            rl_decision, rl_reason, rl_meta = snapshot['decision']
            rl_confidence = float(rl_meta.get('confidence', 50.0))
            rl_policy = alert.get('RL持有策略' if is_held else 'RL空手策略', 'HOLD')
            score = alert['今日評分']
            raw_score = alert['個股原始評分']
            market_ok = alert['大盤安全']
            today_return = alert.get('今日漲幅', 0.0)

            mkt_close = float(snapshot['market']['Close'].iloc[-1])
            mkt_ma20 = float(snapshot['market']['Market_MA20'].iloc[-1])

            # 提取洗盤與變盤特徵
            is_rebel = (not market_ok and raw_score >= 75)
            pro_bottom_breakout = alert.get('專業起漲', False)
            ambush_setup = alert.get('縮量埋伏', False)
            fake_break = alert.get('假跌破', False)
            long_quiet = alert.get('沉寂多時', False)
            quiet_momentum = alert.get('沉寂發動', False)
            is_top_divergent = alert.get('高檔背離', False) or alert.get('乖離過大', False)

            macd_val = alert.get('MACD_數值', 0.0)
            macd_sig = alert.get('MACD_訊號', 0.0)
            is_water_above = (macd_val > 0)
            macd_golden_cross = (macd_val > macd_sig)

            # 前面策略加強版欄位：若 STOCK_GOD 尚未升級，皆以預設值安全處理
            false_breakout_risk = alert.get('假突破風險', False) or alert.get('前高縮量漲停', False)
            trend_up_strong = alert.get('上升趨勢', False)
            strong_candle_structure = alert.get('紅肥綠瘦', False)
            short_term_eligible = alert.get('短線資格', False)
            panic_reversal = alert.get('恐慌反轉', False)
            high_position_strong = alert.get('強勢高位', False)
            high_position_overheat = alert.get('高位過熱', False)
            fresh_theme_score = alert.get('新鮮度分數', 0)

            # --- 5. 繪製 Streamlit 數據面板 ---
            st.info(f"📅 數據日期: **{alert.get('日期', 'N/A')}**")
            st.markdown("#### 規則策略回測")
            st.dataframe(pd.DataFrame(performance_rows({ticker: summary[ticker]}, {ticker: stock_name})),
                         use_container_width=True, hide_index=True)
            st.caption("收盤訊號於次日開盤執行，含研究成本；這是規則策略，與 TD/RL 仲裁及訊號追蹤報酬分開解讀。")
            if extra_swing:
                st.markdown("#### 📈 均線波段策略（獨立研究）")
                prices = snapshot.get('price_frame')
                if not ticker.endswith(('.TW', '.TWO')):
                    st.info("均線波段策略目前只支援台股。")
                elif prices is None or prices.empty:
                    st.info("這次診斷未保留個股歷史行情，請重新按「開始診斷」取得完整結果。")
                else:
                    # Never treat an unfinished intraday bar as a confirmed close.
                    complete = bool(alert.get('日線已收盤', False))
                    source = prices if complete else prices.iloc[:-1]
                    if not complete:
                        st.caption("最新日線尚未確認收盤，以下僅使用先前已完成的日線。")
                    try:
                        swing = evaluate_swing(source, etf=ticker.split('.')[0].startswith('00'))
                        st.write(f"**行情截止日：{swing['date']}｜下一交易日模擬訊號：{swing['signal_label']}**")
                        st.caption(swing['signal_reason'] + "；這是此策略的模擬部位，與實際持股及主系統判定無關。")
                        st.dataframe(pd.DataFrame([swing['summary']]), use_container_width=True, hide_index=True)
                        if swing['trades']:
                            with st.expander("查看最近 5 筆均線波段模擬交易"):
                                st.dataframe(pd.DataFrame(swing['trades'][-5:]), use_container_width=True, hide_index=True)
                        st.caption("20 日均線高於 60 日均線且收盤上穿 20 日線進場；收盤跌破模擬買價 7% 或連續兩日低於 20 日線出場。"
                                   "訊號於收盤產生，回測假設次日開盤成交；每筆最多投入 20% 模擬現金。"
                                   "起始資金 10 萬元，單邊手續費 0.1425%（最低 20 元）、滑價 0.1%，賣出股票稅 0.3%／ETF 0.1%。"
                                   "行情採原系統已調整價格，未計股利現金流；不同資金配置的回測報酬不可直接相比。")
                    except ValueError as exc:
                        st.info(f"均線波段策略資料不足或格式不符：{exc}")
            st.markdown("### 📊 核心數據儀表板")

            col1, col2, col3 = st.columns(3)
            col1.metric(label="今日收盤價", value=f"{alert['收盤價']:.2f}", delta=f"{today_return:.2f}%")

            ma20_status = "🌟 剛站上月線" if alert.get('剛過月線') else f"與月線乖離: {(alert['收盤價']-alert['月線價']):.2f}"
            col2.metric(label="月線 (MA20)", value=f"{alert['月線價']:.2f}", delta=ma20_status, delta_color="off")

            col3.metric(label="技術籌碼評分", value=f"{score} 分", delta=f"原始: {raw_score}分", delta_color="off")

            if extra_fundamentals:
                st.markdown("#### 💎 基本面參考指標")
                f_col1, f_col2, f_col3 = st.columns(3)
                f_col1.metric("現金殖利率 (LTM)", f"{dividend_yield:.2f} %" if dividend_yield is not None else "—")
                f_col2.metric("每股淨值 (NAV)", f"{book_value:.2f}" if book_value is not None else "—")
                f_col3.metric("股價淨值比 (P/B)", f"{pb_ratio:.2f}" if pb_ratio is not None else "—")

            st.markdown("#### 🔍 趨勢與 AI 狀態")
            mkt_status = "🟢 站上月線 (安全)" if market_ok else "🔴 跌破月線 (風險)"
            macd_str = "🟢 水上" if is_water_above else "🔴 水下"
            macd_cross_str = "金叉" if macd_golden_cross else "死叉"
            mkt_name = "標普500" if mkt_ticker == "^GSPC" else "加權指數"

            st.write(f"- **{mkt_name}大盤狀態**: {mkt_status} (指數: {mkt_close:.0f} | 月線: {mkt_ma20:.0f})")
            st.write(f"- **MACD (10,20,8)**: {macd_str} ({macd_cross_str}) | DIF: {macd_val:.2f}")

            st.markdown("#### 🏹 漲停量價結構")
            lu_col1, lu_col2, lu_col3 = st.columns(3)
            lu_col1.metric("量能倍率", f"{alert.get('量能倍率', 0):.2f}x" if isinstance(alert.get('量能倍率', 0), (int, float)) else str(alert.get('量能倍率', 0)))
            lu_col2.metric("區間位置", f"{alert.get('區間位置', 0):.2f}" if isinstance(alert.get('區間位置', 0), (int, float)) else str(alert.get('區間位置', 0)))
            lu_col3.metric("近期漲停數", f"{alert.get('近期漲停數', 0)}")
            st.write(f"- **漲停結構判讀**: {get_limitup_structure(alert)}")
            if false_breakout_risk:
                st.error("🚨 前高附近縮量或假突破風險偏高，短線不宜追價，需等補量或回測支撐確認。")

            st.markdown("#### 📌 七法則短線濾網")
            rule_cols = st.columns(4)
            rule_cols[0].metric("上升趨勢", "✅" if trend_up_strong else "—")
            rule_cols[1].metric("紅肥綠瘦", "✅" if strong_candle_structure else "—")
            rule_cols[2].metric("短線資格", "✅" if short_term_eligible else "—")
            rule_cols[3].metric("新鮮度分數", f"{fresh_theme_score}")
            st.write(f"- **七法則標籤**: {get_rule7_tags(alert)}")

            if ai_success:
                st.write(f"- **GMM 市場分群**: 狀態 {regime_idx}（編號無固定多空意義）")
                st.write(f"- **AI 模型正類機率**: **{meta_prob*100:.1f}%**")
                st.caption("模型正類機率未經機率校準，不能視為交易勝率或未來獲利保證。")
                st.markdown("#### AI 時序留出驗證")
                st.dataframe(pd.DataFrame([{
                    "驗證起日": validation['validation_start'],
                    "訓練樣本": validation['train_samples'],
                    "驗證樣本": validation['test_samples'],
                    "正確率 (%)": round(validation['accuracy'] * 100, 2),
                    "平衡正確率 (%)": round(validation['balanced_accuracy'] * 100, 2),
                    "正類精確率 (%)": round(validation['precision'] * 100, 2),
                    "全部判正類基準 (%)": round(validation['always_positive_accuracy'] * 100, 2),
                }]), use_container_width=True, hide_index=True)
                st.caption("以上評估三重屏障標籤的分類表現，與扣成本交易報酬分開解讀。")
            else:
                st.write("- **AI 統計**: 尚無可用模型機率。" if extra_ai else "- **額外 AI 分類驗證**: 尚未執行，可於補充分析勾選。")

            st.markdown("#### 🧠 TD(0) + Q-Learning 決策層")
            rl_c1, rl_c2, rl_c3, rl_c4 = st.columns(4)
            rl_c1.metric("TD 折現期待", f"{alert.get('TD期待值', 0):+.2f}%", f"樣本支持 {alert.get('TD樣本支持', 0)}", delta_color="off")
            rl_c2.metric("RL 原始動作", rl_policy, "持有模型" if is_held else "空手模型", delta_color="off")
            rl_c3.metric("Q 偏好指數", f"{rl_confidence:.1f} / 100")
            rl_c4.metric("監控狀態", "已列入監控" if is_held else "尚未列入")
            if is_held:
                st.write(f"- **Q值比較**: SELL = **{alert.get('Q賣出', 0):.3f}** ｜ HOLD = **{alert.get('Q續抱', 0):.3f}**")
            else:
                st.write(f"- **Q值比較**: BUY = **{alert.get('Q買入', 0):.3f}** ｜ CASH/HOLD = **{alert.get('Q空手等待', 0):.3f}**")
            st.write(f"- **TD/RL 仲裁理由**: {rl_reason}")
            notice = entry_notice(ticker, stock_name, alert, rl_decision, rl_reason, rl_meta, is_held)
            if notice:
                st.markdown('#### 🎯 進場訊號／預警')
                st.text(notice['message'])
            st.caption(f"模型 {MODEL_VERSION}｜訓練起日 {TRAINING_START_DATE}｜籌碼狀態 {alert.get('籌碼資料狀態', 'unavailable')}")
            st.caption(f"狀態支持 {rl_meta['state_support'] if rl_meta['state_support'] is not None else '未提供'}｜類型 {rl_meta['support_kind']}。Q偏好指數不是勝率；近鄰估計也不是當前狀態的直接樣本。")
            if not rl_meta['schema_compatible']:
                st.warning("核心回傳欄位不完整，缺失資訊標示為未提供；新的進場確認已暫緩。請同步更新 app.py、app_support.py 與 STOCK_GOD.py 並重新啟動服務。")
            if rl_meta['overridden']:
                st.info(f"模型原判 {rl_meta['raw_action']} → 最終 {rl_decision}：{rl_meta['override_reason']}")
            if alert.get('籌碼資料狀態', 'unavailable') not in ('available', 'not_applicable'):
                st.warning("法人資料缺失或不完整，相關評分未獲完整資料支持；目前不是零買賣超的確認。")
            st.caption("監控清單是訊號追蹤紀錄；模型的持有／空手情境依清單切換，不代表券商實際部位。")
            if alert.get('TD_RL錯誤'):
                st.caption(f"⚠️ TD/RL 補算失敗，已安全回退原策略：{alert.get('TD_RL錯誤')}")

            st.markdown("---")

            # --- 6. 核心判定：TD/RL 為最終仲裁，原技術面保留為硬性風控與狀態特徵 ---
            st.markdown("### 🎯 最終系統判定｜TD/RL 仲裁")
            add_to_watchlist_flag = (rl_decision == "BUY")

            if rl_decision == "BUY":
                st.success(f"👉 最終判定: 🟢 **【買入】**  {rl_reason}")
            elif rl_decision == "SELL":
                st.error(f"👉 最終判定: 🔴 **【賣出】**  {rl_reason}")
            elif rl_decision == "WATCH":
                hold_text = "／續抱" if is_held else ""
                st.warning(f"👉 最終判定: 🟡 **【關注期待{hold_text}】**  {rl_reason}")
            else:
                st.info(f"👉 最終判定: ⚪ **【不理會】**  {rl_reason}")

            # Meta-Labeling 保留為交叉驗證提示，不覆蓋 TD/RL 最終策略
            if ai_success and meta_prob < 0.6 and rl_decision == "BUY":
                st.caption(f"⚠️ 交叉提醒：Meta-Labeling 模型正類機率為 {meta_prob*100:.1f}%，雖 TD/RL 判為買入，仍建議降低初始部位。")

            # --- 7. 同步訊號監控狀態，保留原始參考成本與日期 ---
            if fresh_run:
                watchlist = load_watchlist()
                old_entry = watchlist.get(ticker)
                if sync_watchlist(watchlist, ticker, stock_name, alert, rl_decision):
                    save_watchlist(watchlist)
                    if old_entry is None and ticker in watchlist:
                        st.success(f"📌 已將 {stock_name} ({ticker}) 納入訊號監控，參考價: {alert['收盤價']}")
                    elif old_entry is not None and ticker not in watchlist:
                        st.warning(f"📤 已將 {stock_name} ({ticker}) 移出訊號監控；原參考成本: {old_entry.get('加入價格', 'N/A')}")

            st.markdown("---")

            # --- 8. 主力行為細節與歷史紀錄 ---
            col_l, col_r = st.columns(2)
            with col_l:
                st.markdown("### 🏹 主力洗盤辨識")
                if false_breakout_risk:
                    st.error("🚨 **警告：【前高縮量假突破風險】**\n\n價格接近前高但量能不足，可能尚未真正消化套牢賣壓，需等補量續攻或回測不破。")
                elif is_top_divergent:
                    st.error("🚨 **警告：【誘多出貨風險】**\n\n股價雖處高檔，但動能背離或乖離過大。切勿追高。")
                elif fake_break:
                    st.success("🛡️ **偵測到【假跌破真拉抬】**\n\n近期刻意殺破支撐後迅速收回。這代表主力洗盤成功，下方籌碼已換手，後市看好。")
                elif ambush_setup:
                    st.info("🎭 **偵測到【縮量洗盤】**\n\n股價回落且量能極度萎縮。主力正在壓低吃貨。")
                else:
                    st.write("📊 目前無極端的洗盤或出貨特徵。")

                st.markdown("### 🚀 變盤與攻擊預警")
                if quiet_momentum:
                    st.success("🌋 **標的特徵：【沉寂後帶量噴發】**\n\n經歷長期的窄幅震盪後，今日突然爆量起漲。此為明確的變盤攻擊訊號！")
                elif long_quiet:
                    st.info("🧘 **標的特徵：【橫盤沉寂中】**\n\n股價已長時間處於窄幅震盪區間 (震幅 < 10%)。這是在蹲下準備跳躍，建議先加入觀察，一旦帶量突破將是噴發。")
                elif pro_bottom_breakout:
                    st.success("🌊 **標的特徵：【VCP 波動收斂突破】**\n\n籌碼極限壓縮後今日帶量突破，建議建立核心部位。")
                else:
                    st.write("📊 目前無明顯的變盤特徵。")

                st.markdown("### 📌 七法則細節")
                if trend_up_strong and strong_candle_structure and short_term_eligible:
                    st.success("✅ **短線結構完整**：同時具備上升趨勢、紅肥綠瘦與近期漲停/新高/新量資格。")
                elif trend_up_strong or strong_candle_structure or short_term_eligible:
                    st.info(f"📊 **部分條件成立**：{get_rule7_tags(alert)}")
                elif panic_reversal:
                    st.info("🔄 **逆向觀察**：連續下跌後出現止跌收紅，適合觀察，不宜直接重倉。")
                else:
                    st.write("目前七法則短線濾網尚未形成完整共振。")

            with col_r:
                st.markdown("### 📋 規則回測交易紀錄（歷史模擬）")
                history = backtest_history_view(stock_logs, alert['日期'])
                st.caption(f"行情截止日：{history['data_date']}｜最後規則交易日：{history['latest_trade_date'] or '無交易'}。以下為規則回測，與今日 TD/RL 訊號及券商成交分開解讀。")
                show_history = st.checkbox("顯示全部期間的最後 5 筆回測交易", key='show_full_rule_history')
                visible_logs = history['historical'] if show_history else history['recent']
                if visible_logs:
                    st.caption("整段回測最後 5 筆" if show_history else "近 90 日內最後 5 筆回測交易")
                    for log in visible_logs:
                        st.text(f"• {log}")
                else:
                    st.info("本次回測沒有交易紀錄。" if show_history else "近 90 日沒有規則回測交易，可勾選查看較早的歷史模擬紀錄。")
                st.caption("當日關注／買入／續抱／賣出，請至選單 6「每日訊號清單」查閱已存檔訊號。")

        except Exception as e:
            st.error(f"執行分析時發生錯誤: {e}")
# ==========================================
# 3️⃣ 策略回測
# ==========================================
elif menu == "3. 📈 策略回測":
    st.header("📈 策略回測摘要")
    st.write("分析固定觀察名單的規則策略：收盤訊號於次日開盤執行，扣除買入 0.08%／賣出 0.38% 的研究成本。")
    st.caption("此頁不是完整 TD/RL 仲裁策略回測；勝率只計已平倉交易，尚無平倉時留白。漲跌停與成交限制未模擬。")
    
    if st.button("執行回測", type="primary"):
        with st.spinner("正在計算歷史回測數據..."):
            STATIC_YF_MAP = {k: v for k, v in STOCK_MAP.items()}
            system = TaiwanStockTradingSystem(tickers=list(STATIC_YF_MAP.keys()), start_date=TRAINING_START_DATE)
            
            summary, alerts, logs = run_system_analysis(system)
            if not summary:
                st.info("目前沒有可回測資料，請稍後重試。")
                st.stop()
            
            st.subheader("📊 回測結果")
            st.dataframe(pd.DataFrame(performance_rows(summary, STATIC_YF_MAP)), use_container_width=True, hide_index=True)

# ==========================================
# 4️⃣ 使用者指定紀錄的歷史追蹤分析
# ==========================================
elif menu == "4. 🗂️ 歷史追蹤績效":
    st.header("🗂️ 歷史追蹤績效")
    st.write("依 LINE 推播的監控清單快照與目前監控清單，檢視參考報酬和獲利回吐。")
    st.caption("這些數值是觀察價，並非已實現成交；清單消失不等於賣出，缺失日期與盤中價格不會補造。")
    try:
        root = Path(__file__).resolve().parent
        log_text = (root / "line_push_log.txt").read_text(encoding="utf-8")
        records = json.loads((root / "long_term_watchlist.json").read_text(encoding="utf-8"))
        report = tracking_report(log_text, records)
        c1, c2, c3 = st.columns(3)
        c1.metric("監控快照", report['watchlist_snapshot_count'])
        c2.metric("追蹤段數", report['tracked_episodes'])
        c3.metric("目前清單對上筆數", report['current_episodes_matched'])
        if report['current_episodes_matched'] < len(records):
            st.info("部分目前清單尚無相符推播紀錄，沒有將其報酬補成零。")
        scope = st.radio("顯示範圍", ("全部追蹤", "目前監控"), horizontal=True)
        minimum = st.number_input("最少觀察交易日", min_value=1, value=1, step=1)
        episodes = [e for e in report['episodes'] if e['observed_sessions'] >= minimum
                    and (scope == "全部追蹤" or e['status'] == 'current_watchlist')]
        if episodes:
            columns = {
                'code': '代碼', 'name': '名稱', 'entry_date': '加入日期',
                'reference_cost': '參考成本', 'observed_sessions': '觀察日數',
                'last_observed': '最後觀察時間', 'last_price': '最後觀察價',
                'last_mark_return_pct': '最後參考報酬 (%)',
                'peak_mark_return_pct': '最高參考報酬 (%)',
                'observed_max_drawdown_pct': '觀察最大回撤 (%)',
                'peak_to_last_pct': '高點至最後觀察跌幅 (%)', 'status': '追蹤狀態',
            }
            table = pd.DataFrame(episodes)[list(columns)].rename(columns=columns)
            table['追蹤狀態'] = table['追蹤狀態'].map({
                'current_watchlist': '目前監控',
                'historical_tracking_exit_unconfirmed': '歷史追蹤，出場未確認',
            })
            st.dataframe(table.sort_values('高點至最後觀察跌幅 (%)'), use_container_width=True, hide_index=True)
        else:
            st.info("所選範圍沒有相符紀錄。")
        st.caption("以代碼、加入日期及參考成本區分追蹤段；同一推播日期只保留最後觀察，缺漏可能低估回撤。")
        st.download_button("下載完整追蹤分析 JSON", json.dumps(report, ensure_ascii=False, indent=2),
                           file_name="performance_history.json", mime="application/json")
    except (ImportError, SyntaxError, OSError, ValueError, TypeError) as exc:
        st.error(f"無法載入或讀取追蹤紀錄：{exc}")

# ==========================================
# 5️⃣ 檢查大盤現況
# ==========================================
elif menu == "5. 📊 檢查大盤現況":
    st.header("📊 大盤即時診斷")
    
    # 🌟 新增選項，讓使用者可以選擇美股或台股大盤
    mkt_option = st.radio("請選擇要診斷的大盤:", ("🇹🇼 台股加權指數 (^TWII)", "🇺🇸 美股標普 500 (^GSPC)"), horizontal=True)
    market_ticker = "^TWII" if "TWII" in mkt_option else "^GSPC"
    
    if st.button("開始診斷", type="primary"):
        with st.spinner(f"獲取 {market_ticker} 大盤數據中..."):
            try:
                # 本頁只用當次下載，不寫回跨頁大盤快取。
                df = yf.download(market_ticker, period="3mo", progress=False, auto_adjust=False)
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.get_level_values(0)
                
                if df.empty or len(df) < 25:
                    st.warning("大盤資料不足，請稍後重試。")
                    st.stop()
                df['MA20'] = df['Close'].rolling(window=20).mean()
                df['MA5'] = df['Close'].rolling(window=5).mean()
                
                last_close = float(df['Close'].iloc[-1])
                ma20 = float(df['MA20'].iloc[-1])
                ma5 = float(df['MA5'].iloc[-1])
                prev_close = float(df['Close'].iloc[-2])
                

                change = last_close - prev_close
                pct_change = (change / prev_close) * 100
                dist_to_ma20 = ((last_close - ma20) / ma20) * 100
                
                is_above_ma20 = last_close > ma20
                is_up_trend = ma20 > df['MA20'].iloc[-5]
                
                col1, col2, col3 = st.columns(3)
                col1.metric("目前指數", f"{last_close:.2f}", f"{change:.2f} ({pct_change:.2f}%)")
                col2.metric("月線 (MA20)", f"{ma20:.2f}", f"乖離率: {dist_to_ma20:.2f}%")
                col3.metric("週線 (MA5)", f"{ma5:.2f}")
                
                st.markdown("---")
                if is_above_ma20 and is_up_trend:
                    st.success("🔥 **多頭強勢** (站上月線且月線走揚) \n\n **💡 操作建議:** 適度加碼精選個股")
                elif is_above_ma20 and not is_up_trend:
                    st.warning("⚖️ **高檔震盪** (站上月線但均線走平) \n\n **💡 操作建議:** 挑選獨立強勢股")
                elif not is_above_ma20 and is_up_trend:
                    st.info("🛡️ **支撐測試** (跌破月線但均線仍上揚) \n\n **💡 操作建議:** 觀察是否出現假跌破破底翻")
                else:
                    st.error("❄️ **空頭架構** (跌破月線且均線下彎) \n\n **💡 操作建議:** 嚴控倉位，保留現金")
                    
            except Exception as e:
                st.error(f"無法獲取大盤數據: {e}")

elif menu == "6. 📋 每日訊號清單":
    st.header("📋 每日訊號清單")
    st.caption("讀取盤後掃描存檔，不下載行情、不重跑模型、不發送推播。買入／賣出為系統訊號，並非券商成交。")
    dates = list_report_dates()
    if not dates:
        st.info("尚無每日清單。每日盤後完整掃描會自動存檔；目前排程為週一至週五台北時間 19:00。")
    else:
        selected_date = st.selectbox("清單日期", dates)
        try:
            report = load_daily_report(selected_date)
            if report is None:
                st.info("清單檔案已移動，請重新整理頁面。")
                st.stop()
            status = {'pending': '待傳送', 'sent': '已送出', 'failed': '傳送失敗（同日重跑可重試）',
                      'backfill': '歷史補建，未推播'}
            st.write(f"產生時間：{report['generated_at']}｜行情日期：{report['market_date'] or '無可用資料'}")
            if report['market_date'] and report['report_date'] != report['generated_at'][:10]:
                st.caption("排程或手動掃描晚於行情日；此清單歸屬行情日期，請按日期解讀歷史訊號。")
            st.caption(f"LINE 狀態：{status.get(report['delivery']['status'], '未記錄')}｜價格基準：{report['price_basis']}")
            if report['delivery']['status'] == 'backfill':
                st.info(report.get('backfill_note', '此為歷史補建報告，未執行 LINE 推播，請勿視為新的即時訊號。'))
            metrics = st.columns(4)
            for column, (key, label) in zip(metrics, CATEGORIES.items()):
                column.metric(label, len(report[key]))
            st.caption("當日買入／賣出會保留同日先前掃描的訊號；同一股票若當日先買後賣，可同時列在兩類。關注與續抱顯示最新掃描狀態。")
            scope = st.radio("清單類別", ['全部', *CATEGORIES.values()], horizontal=True)
            download_rows = []
            for key, label in CATEGORIES.items():
                rows = [{
                    '類別': label, '代碼': row['ticker'], '名稱': row['name'],
                    '資料日期': row['data_date'], '收盤參考價': row['close'],
                    '狀態': row.get('status', row['action']), '模型原判': row['raw_action'],
                    '最終策略': row['action'], '判斷理由': row['reason'],
                    '訊號首次記錄': row.get('signal_recorded_at'),
                    '參考加入日期': row.get('entry_date'), '原參考成本': row.get('reference_cost'),
                    '參考報酬 (%)': row.get('reference_return_pct'),
                    '評分': row['score'], 'TD期待 (%)': row['td_expected_pct'],
                    '籌碼狀態': row['chip_status'], '狀態樣本': row['state_support'],
                    '樣本類型': row['support_kind'], '模型版本': row['model_version'],
                    '風控觸發': '、'.join(row['risk_reasons']),
                } for row in report[key]]
                download_rows.extend(rows)
                if scope in ('全部', label):
                    st.subheader(label)
                    if rows:
                        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
                    else:
                        st.info("本類無股票。")
            if report['unavailable']:
                st.warning("部分股票的行情缺失、日期落後或尚未收盤，未將其列為本次確認的買入／賣出或續抱。")
                st.dataframe(pd.DataFrame(report['unavailable'])[['ticker', 'name', 'reason']].rename(
                    columns={'ticker': '代碼', 'name': '名稱', 'reason': '待確認原因'}),
                    use_container_width=True, hide_index=True)
            st.download_button("下載清單 JSON", json.dumps(report, ensure_ascii=False, indent=2),
                               file_name=f'daily_signals_{selected_date}.json', mime='application/json')
            st.download_button("下載清單 CSV", pd.DataFrame(download_rows).to_csv(index=False).encode('utf-8-sig'),
                               file_name=f'daily_signals_{selected_date}.csv', mime='text/csv')
        except (OSError, ValueError, TypeError, KeyError) as exc:
            st.error(f"無法讀取每日清單：{exc}")


# 7️⃣ Trade Dashboard（唯讀）
elif menu == "7. 📊 Trade Dashboard":
    from trade_dashboard import render_trade_dashboard
    render_trade_dashboard(list_report_dates, load_daily_report, CATEGORIES)

# 8️⃣ 大盤低點獵手（非理性下殺分批計畫）
elif menu == "8. 🪤 大盤低點獵手":
    import bottom_hunter as _bh
    importlib.reload(_bh).render_bottom_hunter()

# 9️⃣ 每日進出模擬（重播實際推播紀錄，唯讀）
elif menu == "9. ▶️ 每日進出模擬":
    import portfolio_replay
    import replay_dashboard
    importlib.reload(portfolio_replay)  # 雲端更新後避免沿用舊模組
    importlib.reload(replay_dashboard).render_replay_dashboard()
