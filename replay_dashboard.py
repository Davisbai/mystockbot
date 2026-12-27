"""每日進出模擬頁面：▶ 播放逐日變化、績效、交易明細。唯讀。"""
import json
import math
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import portfolio_replay as replay

ROOT = Path(__file__).resolve().parent
NEW_RULES = f'新方式：大盤站上月線才買、開高逾 {replay.MAX_GAP:.0%} 不買、虧 {replay.STOP_LOSS:.0%} 停損'
OLD_RULES = '原始訊號'


@st.cache_data(show_spinner=False)
def _parse(path, modified, size):
    text = Path(path).read_text(encoding='utf-8')
    return (*replay.parse_push_log(text), replay.tdrl_start(text))


@st.cache_data(ttl=3600, show_spinner=False)
def _live_bars(codes, start):
    """一次下載所有曾進出的股票；未還原股價，股利另計為現金。"""
    import yfinance as yf
    bars = {}
    remaining = list(codes)
    for suffix in ('.TW', '.TWO'):
        if not remaining:
            break
        frame = yf.download([c + suffix for c in remaining], start=start, auto_adjust=False,
                            actions=True, group_by='ticker', progress=False, threads=True)
        for code in list(remaining):
            if frame.empty or code + suffix not in frame.columns.get_level_values(0):
                continue
            one = frame[code + suffix].reindex(columns=['Open', 'High', 'Low', 'Close', 'Dividends'])
            one = one.dropna(subset=['Open', 'High', 'Low', 'Close'])
            one = one[(one[['Open', 'High', 'Low', 'Close']] > 0).all(axis=1)]
            if one.empty:
                continue
            one.index = pd.DatetimeIndex(one.index).tz_localize(None).normalize()
            one['Dividends'] = one['Dividends'].fillna(0.0)
            bars[code] = one[~one.index.duplicated(keep='last')].sort_index()
            remaining.remove(code)
    if replay.BENCHMARK not in bars:
        raise ValueError('抓不到 0050 行情，無法建立交易日曆')
    return bars


def player_data(result, benchmark, stages=()):
    """整理成播放器用的逐日資料。"""
    by_day = {}
    for order in result['orders'].to_dict('records') if len(result['orders']) else []:
        by_day.setdefault(order['日期'], []).append({
            's': 'B' if order['動作'] == '買進' else 'S', 'k': order['代碼'], 'n': order['名稱'],
            'q': order['成交價'], 'v': order['金額'],
            'g': None if order['動作'] == '買進' else order['損益']})
    days = []
    stages = [(pd.Timestamp(start), name) for start, name in stages]
    for (day, row), book in zip(result['daily'].iterrows(), result['books']):
        mark = benchmark.get(day)
        stage = [name for start, name in stages if start <= day]
        days.append({'d': day.strftime('%Y-%m-%d'), 't': stage[-1] if stage else '', 'a': row['總資產'], 'm': row['現金'], 'p': row['當日損益'],
                     'c': row['累積報酬 (%)'],
                     'b': None if mark is None or not math.isfinite(mark) else float(mark),
                     'o': by_day.get(day, []),
                     'h': [{'k': h['code'], 'n': h['name'], 'v': h['value'], 'r': h['ret']}
                           for h in sorted(book, key=lambda h: -h['ret'])]})
    return days


def player_html(days):
    data = json.dumps(days, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    return (ROOT / 'replay_player.html').read_text(encoding='utf-8').replace('__DATA__', data)


def _money(value):
    return '—' if pd.isna(value) else f'{value:,.0f}'


def _percent(value):
    return '—' if pd.isna(value) else f'{value:+.2f}%'


def _table(frame, name):
    shown = frame.copy()
    for column in shown.columns:
        if pd.api.types.is_datetime64_any_dtype(shown[column]) and column != '訊號時間':
            shown[column] = shown[column].dt.strftime('%Y-%m-%d')
        elif pd.api.types.is_float_dtype(shown[column]):
            shown[column] = shown[column].round(2)
    st.dataframe(shown, use_container_width=True, hide_index=True)
    st.download_button(f'下載{name} CSV', shown.to_csv(index=False).encode('utf-8-sig'),
                       file_name=f'replay_{name}.csv', mime='text/csv', key=f'replay_dl_{name}')


def render_replay_dashboard():
    st.header('▶️ 每日進出模擬')
    st.write('假設從選定那天起，完全照系統的監控清單買賣，逐日看進出與獲利。')
    log = ROOT / 'line_push_log.txt'
    if not log.exists():
        st.info('找不到推播紀錄 line_push_log.txt。')
        return
    stat = log.stat()
    snapshots, quotes, model_start = _parse(str(log), stat.st_mtime, stat.st_size)
    if len(snapshots) < 2:
        st.info('推播紀錄不足，至少需要兩次監控清單。')
        return

    first, final = snapshots[0][0].date(), snapshots[-1][0].date()
    stages, choices = [(first, '舊規則')], {f'第一天（{first}）': first}
    if model_start and first < model_start < final:
        stages.append((model_start, 'TD/RL'))
        choices[f'TD/RL 上線（{model_start}）'] = model_start
    choices['自訂日期'] = None
    start = choices[st.radio('從哪天開始', list(choices), horizontal=True, key='replay_start')]
    if start is None:
        start = st.date_input('開始日期', value=first, min_value=first, max_value=final, key='replay_date')
    improved = st.radio('進出方式', (NEW_RULES, OLD_RULES), horizontal=True, key='replay_rules') == NEW_RULES
    a, b = st.columns(2)
    capital = a.number_input('起始資金（元）', min_value=10_000, value=1_000_000, step=100_000, key='replay_capital')
    limit = b.slider('最多同時持有幾檔（資金平均分配）', 5, 50, 20, 5, key='replay_limit')
    core = st.slider('0050 占比（%，第一天買進後一路持有）', 0, 90, 0, 10, key='replay_core',
                     help='其餘資金照上面的進出方式操作；之後不再平衡。')
    initial = st.checkbox('第一天也買進清單上既有的股票', value=False, key='replay_initial',
                          help='不勾選：從空手開始，只跟新出現的買進訊號。')

    events = replay.build_events(snapshots, start, initial)
    if not events:
        st.info('這段期間沒有進出訊號。')
        return
    execution, missing, repaired = 'next_open', [], []
    try:
        with st.spinner('下載歷史行情…（第一次較久）'):
            codes = tuple(sorted({e['code'] for e in replay.build_events(snapshots, None, True)} | {replay.BENCHMARK}))
            bars = _live_bars(codes, str(first - pd.Timedelta(days=60)))
        calendar = bars[replay.BENCHMARK].index
        for code, frame in bars.items():
            bars[code], dates = replay.repair_splits(frame)
            repaired += [f'{code}（{day:%m/%d}）' for day in dates]
        missing = sorted({e['code'] for e in events} - set(bars))
    except Exception as exc:
        st.warning(f'抓不到歷史行情（{type(exc).__name__}），改用推播當下的參考價成交。'
                   '實際上推播時已收盤，買不到這個價格，結果僅供粗估。')
        execution, bars = 'signal_price', replay.archived_bars(quotes)
        calendar = pd.DatetimeIndex(sorted({day for frame in bars.values() for day in frame.index}))
    # 訊號在 start 當天推播，最早的成交日不會早於前一個平日。
    begin = pd.Timestamp(start) if execution == 'next_open' else replay.quote_session(events[0]['time'])
    calendar = calendar[calendar >= begin]
    if calendar.empty:
        st.info('開始日期之後還沒有交易日。')
        return

    if improved and execution != 'next_open':
        st.info('沒有完整行情可用，暫時只套用停損，「大盤月線」與「開高不買」無法判斷。')

    if core and execution != 'next_open':
        st.info('抓不到 0050 完整行情，這次不計入 0050 占比。')
        core = 0
    by_day = replay.index_bars(bars)
    market = replay.market_above_average(bars[replay.BENCHMARK]) if execution == 'next_open' else None

    def run(count, new, core=core):
        core_money = capital * core / 100
        rules = {'max_gap': replay.MAX_GAP, 'stop_loss': replay.STOP_LOSS, 'market': market} if new else {}
        picked = replay.simulate(events, bars, calendar, capital=capital - core_money, allocation=1 / count,
                               max_positions=count, execution=execution, by_day=by_day, **rules)
        return replay.add_core(picked, bars[replay.BENCHMARK], core_money) if core else picked

    result = run(limit, improved)
    summary = replay.summarize(result)
    bench = (replay.benchmark_return(bars[replay.BENCHMARK], calendar)
             if execution == 'next_open' else pd.Series(dtype=float))

    row = st.columns(4)
    row[0].metric('總報酬', _percent(summary['總報酬 (%)']), f"{summary['總損益']:+,.0f} 元", delta_color='inverse')
    row[1].metric('同期 0050', _percent(bench.iloc[-1]) if len(bench) else '—')
    row[2].metric('最大回撤', _percent(summary['最大回撤 (%)']))
    row[3].metric('勝率', '—' if pd.isna(summary['勝率 (%)']) else f"{summary['勝率 (%)']:.1f}%",
                  f"{summary['完成交易']} 筆已賣出", delta_color='off')
    row = st.columns(4)
    row[0].metric('已實現損益', _money(summary['已實現損益']))
    row[1].metric('未實現損益', _money(summary['未實現損益']))
    row[2].metric('平均每筆獲利', _money(summary['平均獲利']))
    row[3].metric('平均每筆虧損', _money(summary['平均虧損']))

    segments = replay.segment_returns(result, stages, bench)
    if len(segments) > 1:
        st.subheader('分段績效')
        for column in ('起', '迄'):
            segments[column] = segments[column].dt.strftime('%Y-%m-%d')
        st.dataframe(segments.round(2), use_container_width=True, hide_index=True)

    st.subheader('逐日播放')
    components.html(player_html(player_data(result, bench, stages)), height=880, scrolling=True)

    tabs = st.tabs(['已完成交易', '目前持股', '每日損益', '所有進出', '沒買到的訊號', '新舊方式比較', '0050 占比比較'])
    for tab, key, name in zip(tabs, ('trades', 'holdings', 'daily', 'orders', 'skipped'),
                              ('已完成交易', '目前持股', '每日損益', '所有進出', '沒買到的訊號')):
        with tab:
            frame = result[key]
            if frame.empty:
                st.info('沒有資料。')
            else:
                _table(frame.reset_index().iloc[::-1] if key == 'daily' else frame.iloc[::-1], name)
    with tabs[5]:
        st.caption('訊號常比資金多，買得到哪幾檔會大幅影響結果。各檔數差距越大，代表績效越靠運氣。')
        rows = []
        for count in (5, 10, 20, 30, 50):
            new, old = (replay.summarize(run(count, flag)) for flag in (True, False))
            rows.append({'最多檔數': count, '新方式報酬 (%)': new['總報酬 (%)'], '原始報酬 (%)': old['總報酬 (%)'],
                         '新方式回撤 (%)': new['最大回撤 (%)'], '原始回撤 (%)': old['最大回撤 (%)'],
                         '新方式勝率 (%)': new['勝率 (%)'], '原始勝率 (%)': old['勝率 (%)']})
        st.dataframe(pd.DataFrame(rows).round(2), use_container_width=True, hide_index=True)

    with tabs[6]:
        if execution != 'next_open':
            st.info('需要 0050 完整行情才能比較。')
        else:
            rows = []
            for share in (0, 20, 50, 70, 80, 90):
                item = replay.summarize(run(limit, improved, share))
                rows.append({'0050 占比 (%)': share, '總報酬 (%)': item['總報酬 (%)'], '最大回撤 (%)': item['最大回撤 (%)'],
                             '期末資產': item['期末資產']})
            st.dataframe(pd.DataFrame(rows).round(2), use_container_width=True, hide_index=True)

    if repaired:
        st.caption(f"已修正未還原的分割／減資：{'、'.join(repaired)}")
    if missing:
        st.caption(f"{len(missing)} 檔抓不到行情，未納入：{'、'.join(missing[:20])}")
    if len(result['waiting']):
        st.caption(f"{len(result['waiting'])} 筆最新訊號要等下一個交易日開盤才成交。")
    with st.expander('計算方式與限制'):
        st.markdown(
            '- 股票新出現在監控清單＝買進，從清單消失＝賣出；手動移除清單也會被當成賣出。\n'
            '- 推播後的第一個開盤價成交；整天鎖漲停買不到，鎖跌停順延賣出。\n'
            f'- 新方式：前一日 0050 收盤在 {replay.MARKET_WINDOW} 日線下就不開新倉；'
            f'開盤比前一日收盤高出 {replay.MAX_GAP:.0%} 以上就放棄；收盤跌破成本 {replay.STOP_LOSS:.0%}，'
            '下一個開盤停損。停損後要等股票重新出現在清單才會再買。\n'
            '- 新方式是看過這段歷史才挑的，未來效果可能較差；它只用在模擬，沒有改變每日推播訊號。\n'
            '- 買進成本 0.08%、賣出 0.38%；現金股利計入除息日，可買零股。\n'
            '- TD/RL 上線前是舊版規則，兩段績效不能混為同一個模型。\n'
            '- 這是照過去訊號的模擬，不是你的券商實際成交，也不代表未來績效。')
