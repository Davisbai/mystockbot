"""逐日重播系統當時實際推播的監控清單，模擬一個投資組合的進出與損益。

資料來源是 line_push_log.txt 的【長期監控清單】快照：代碼出現＝買進，消失＝賣出。
只用推播當下已存在的資訊，不以今天的模型重算過去，因此沒有偷看未來的問題。
此模組唯讀：不下單、不修改監控清單。
"""
import datetime as dt
import re

import numpy as np
import pandas as pd

BUY_COST = 0.0008   # 與既有回測相同的研究假設
SELL_COST = 0.0038
MARKET_OPEN = dt.time(9, 0)
BENCHMARK = '0050'
MAX_GAP = 0.02     # 新進出方式：開盤比前一日收盤高出超過 2% 不追
MARKET_WINDOW = 20  # 新進出方式：0050 站上 20 日線才開新倉
STOP_LOSS = 0.08   # 新進出方式：收盤跌破成本 8%，次一開盤賣出

_STAMP = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] 推播紀錄', re.M)
_HOLDING = re.compile(
    r'([^\n]+?)\s*\((\d{4,6}[A-Z]?)\)\s*\n[^\n]*買入日期:\s*(\S+)\s*\n'
    r'[^\n]*成本:\s*([\d.]+)\s*➔\s*現價:\s*([\d.]+)')
_QUOTE = re.compile(r'\((\d{4,6}[A-Z]?)\)[^\n]*\n漲幅:[^\n]*?收盤:\s*([\d.]+)')


def parse_push_log(text):
    """回傳 (清單快照, 觀察價)；依推播時間排序。"""
    marks = list(_STAMP.finditer(text))
    snapshots, quotes = {}, []
    for i, mark in enumerate(marks):
        stamp = dt.datetime.strptime(mark[1], '%Y-%m-%d %H:%M:%S')
        block = text[mark.end():marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        quotes += [(stamp, code, float(price)) for code, price in _QUOTE.findall(block)]
        if '【長期監控清單】' not in block:
            continue
        held = {}
        for name, code, _, _, price in _HOLDING.findall(block):
            held[code] = name.strip()
            quotes.append((stamp, code, float(price)))
        # 解析不到持股時，只有明確寫「目前無持股標的」才視為清空。
        if held or '目前無持股標的' in block:
            snapshots[stamp] = held
    return sorted(snapshots.items()), sorted(q for q in quotes if q[2] > 0)


def segment_returns(result, boundaries, benchmark):
    """依 [(起始日, 名稱)] 切段，各段報酬以前一段期末資產為基準。"""
    daily, trades = result['daily'], result['trades']
    rows, base, base_mark = [], result['capital'], 0.0
    for i, (start, name) in enumerate(boundaries):
        end = boundaries[i + 1][0] if i + 1 < len(boundaries) else None
        inside = lambda days: (days >= pd.Timestamp(start)) & (True if end is None else days < pd.Timestamp(end))
        part = daily[inside(daily.index)]
        if part.empty:
            continue
        closed = trades[inside(trades['賣出日'])] if len(trades) else trades
        final, marks = part['總資產'].iloc[-1], benchmark.reindex(part.index).dropna()
        mark = marks.iloc[-1] if len(marks) else np.nan
        rows.append({'階段': name, '起': part.index[0], '迄': part.index[-1],
                     '報酬 (%)': (final / base - 1) * 100,
                     '同期 0050 (%)': ((1 + mark / 100) / (1 + base_mark / 100) - 1) * 100,
                     '賣出筆數': len(closed),
                     '勝率 (%)': (closed['損益'] > 0).mean() * 100 if len(closed) else np.nan})
        base, base_mark = final, mark
    return pd.DataFrame(rows)


def tdrl_start(text):
    """第一次出現 TD/RL 判定的推播日；之前是舊版規則策略。"""
    position = text.find('TD/RL')
    marks = [m for m in _STAMP.finditer(text) if m.start() < position]
    return dt.date.fromisoformat(marks[-1][1][:10]) if marks else None


def build_events(snapshots, start=None, include_initial=False):
    """比較相鄰快照，產生依時間排序的 BUY/SELL 事件。"""
    snapshots = [s for s in snapshots if start is None or s[0].date() >= start]
    if not snapshots:
        return []
    events = []
    previous = {} if include_initial else snapshots[0][1]
    for stamp, held in snapshots:
        for code in previous:
            if code not in held:
                events.append({'time': stamp, 'code': code, 'name': previous[code], 'side': 'SELL'})
        for code in held:
            if code not in previous:
                events.append({'time': stamp, 'code': code, 'name': held[code], 'side': 'BUY'})
        previous = held
    return events


def quote_session(stamp):
    """推播中的價格屬於哪個交易日：開盤前的推播屬於前一個平日。"""
    day = stamp.date()
    if stamp.time() < MARKET_OPEN:
        day -= dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return pd.Timestamp(day)


def archived_bars(quotes):
    """離線備援：每個推播日一個觀察價，沒有開高低。"""
    table = {}
    for stamp, code, price in quotes:
        table.setdefault(code, {})[quote_session(stamp)] = price
    bars = {}
    for code, values in table.items():
        close = pd.Series(values, dtype=float).sort_index()
        bars[code] = pd.DataFrame({'Open': close, 'High': close, 'Low': close,
                                   'Close': close, 'Dividends': 0.0})
    return bars


def repair_splits(frame, threshold=0.15, listing_days=5):
    """修正資料源未還原的分割／減資。回傳 (修正後價格, 修正日期)。

    台股單日漲跌上限 10%，開盤與收盤都比前一日收盤跳動超過 15% 只能是股本變動或資料
    斷層；把之前的價格等比例調整。新上市前五日沒有漲跌幅限制，不處理。
    """
    frame = frame.astype(float)
    fixed = []
    previous = frame['Close'].shift()
    for i in range(listing_days, len(frame)):
        opening = frame['Open'].iloc[i] / previous.iloc[i]
        closing = frame['Close'].iloc[i] / previous.iloc[i]
        if min(abs(opening - 1), abs(closing - 1)) <= threshold or (opening - 1) * (closing - 1) < 0:
            continue
        # 接近常見分割倍數時保留當日真實漲跌；否則視隔夜報酬為零。
        ratio = max(opening, 1 / opening)
        whole = min((2, 3, 4, 5, 10, 20, 25, 50, 100), key=lambda n: abs(ratio / n - 1))
        exact = whole if opening > 1 else 1 / whole
        factor = exact if abs(opening / exact - 1) <= 0.105 else opening
        frame.iloc[:i] = frame.iloc[:i] * factor
        fixed.append(frame.index[i])
    return frame, fixed


def _locked(bar, previous_close, direction):
    """整天只有一個價格且接近漲／跌停，視為鎖死無法成交。"""
    if not previous_close or bar['High'] != bar['Low']:
        return False
    return direction * (bar['Open'] / previous_close - 1) >= 0.09


def index_bars(bars):
    """{代碼: 價格表} → {日期: {代碼: 當日價格}}。"""
    by_day = {}
    for code, frame in bars.items():
        for day, bar in frame.to_dict('index').items():
            by_day.setdefault(day, {})[code] = bar
    return by_day


def _performance(ledger, capital):
    ledger['當日損益'] = ledger['總資產'].diff().fillna(ledger['總資產'].iloc[0] - capital)
    ledger['累積報酬 (%)'] = (ledger['總資產'] / capital - 1) * 100
    peak = ledger['總資產'].cummax().clip(lower=capital)
    ledger['回撤 (%)'] = (ledger['總資產'] / peak - 1) * 100
    return ledger


def simulate(events, bars, calendar, capital=1_000_000, allocation=0.10, max_positions=10,
             execution='next_open', buy_cost=BUY_COST, sell_cost=SELL_COST,
             max_gap=None, stop_loss=None, market=None, by_day=None):
    """逐日模擬。

    execution='next_open'：訊號推播後第一個開盤價成交（9:00 前推播可當日成交）。
    execution='signal_price'：以推播當下的參考價成交，只供沒有行情時備援，偏樂觀。
    max_gap：開盤漲幅超過此值就放棄買進。stop_loss：收盤（含已領股利）低於成本此幅度，
    次一開盤賣出。market：前一日為 False 時不開新倉。三者預設關閉，等同完全照原始訊號進出。
    by_day：index_bars(bars) 的結果，重複模擬時傳入可省去整理時間。
    """
    if capital <= 0 or not 0 < allocation <= 1 or max_positions < 1:
        raise ValueError('資金、單檔比例與檔數必須為正')
    calendar = pd.DatetimeIndex(calendar).unique().sort_values()
    live = execution == 'next_open'
    by_day = index_bars(bars) if by_day is None else by_day
    due, waiting = {}, []
    for event in events:
        if live:
            first = pd.Timestamp(event['time'].date())
            if event['time'].time() >= MARKET_OPEN:
                first += pd.Timedelta(days=1)
        else:
            first = quote_session(event['time'])
        position = calendar.searchsorted(first)
        if position == len(calendar):
            waiting.append(event)
        else:
            # 同一檔在同一次開盤前有多個訊號，以最後一個為準。
            slot = due.setdefault(calendar[position], {})
            slot.pop(event['code'], None)
            slot[event['code']] = event

    cash, positions, last = float(capital), {}, {}
    pending_sells, daily, orders, trades, skipped, books = {}, [], [], [], [], []

    for day in calendar:
        today = by_day.get(day, {})
        dividend = 0.0
        for code, held in positions.items():
            if code in today:
                amount = held['shares'] * float(today[code].get('Dividends', 0) or 0)
                held['dividends'] += amount
                dividend += amount
        cash += dividend

        slot = due.get(day, {})
        for code, event in slot.items():
            if event['side'] == 'SELL' and code in positions:
                pending_sells[code] = event
            elif event['side'] == 'BUY' and pending_sells.get(code, {}).get('reason') != '停損':
                pending_sells.pop(code, None)

        for code in list(pending_sells):
            bar = today.get(code)
            if bar is None or (live and _locked(bar, last.get(code), -1)):
                continue  # 停牌、缺價或跌停鎖死：順延到下一個可成交日
            event, held = pending_sells.pop(code), positions.pop(code)
            price = float(bar['Open'])
            proceeds = held['shares'] * price * (1 - sell_cost)
            cash += proceeds
            profit = proceeds + held['dividends'] - held['cost']
            trades.append({'代碼': code, '名稱': held['name'], '買進日': held['date'], '買進價': held['price'],
                           '賣出日': day, '賣出價': price, '股數': held['shares'],
                           '損益': profit, '報酬率 (%)': profit / held['cost'] * 100,
                           '持有天數': (day - held['date']).days, '賣出原因': event.get('reason', '賣出訊號')})
            orders.append({'日期': day, '動作': '賣出', '代碼': code, '名稱': held['name'], '成交價': price,
                           '股數': held['shares'], '金額': proceeds, '損益': profit,
                           '訊號時間': event['time']})

        equity_open = cash + sum(
            held['shares'] * (float(today[code]['Open']) if code in today else last.get(code, held['price']))
            for code, held in positions.items())
        market_ok = True
        if market is not None:
            known = market.index.searchsorted(day) - 1  # 只能看到前一個交易日
            market_ok = known >= 0 and bool(market.iloc[known])
        for code, event in slot.items():
            if event['side'] != 'BUY' or code in positions:
                continue
            bar = today.get(code)
            if bar is None:
                reason = '當日無行情'
            elif not market_ok:
                reason = '大盤在月線下'
            elif live and _locked(bar, last.get(code), 1):
                reason = '漲停鎖死買不到'
            elif live and max_gap is not None and last.get(code) and bar['Open'] / last[code] - 1 > max_gap:
                reason = f'開高超過 {max_gap:.0%} 不追'
            elif len(positions) >= max_positions:
                reason = '已達持股上限'
            else:
                price = float(bar['Open'])
                budget = min(equity_open * allocation, cash)
                shares = int(budget / (price * (1 + buy_cost)))
                # 現金不足半個部位就不進場，避免留下沒有意義的零碎持股。
                reason = '現金不足' if budget < equity_open * allocation / 2 or shares < 1 else None
            if reason:
                skipped.append({'日期': day, '代碼': code, '名稱': event['name'], '原因': reason})
                continue
            cost = shares * price * (1 + buy_cost)
            cash -= cost
            positions[code] = {'name': event['name'], 'date': day, 'price': price,
                               'shares': shares, 'cost': cost, 'dividends': 0.0}
            orders.append({'日期': day, '動作': '買進', '代碼': code, '名稱': event['name'], '成交價': price,
                           '股數': shares, '金額': cost, '損益': np.nan, '訊號時間': event['time']})

        for code, bar in today.items():
            last[code] = float(bar['Close'])
            held = positions.get(code)
            if held and stop_loss is not None and code not in pending_sells:
                if last[code] + held['dividends'] / held['shares'] <= held['price'] * (1 - stop_loss):
                    pending_sells[code] = {'time': day + pd.Timedelta(hours=13, minutes=30), 'code': code,
                                           'name': held['name'], 'side': 'SELL', 'reason': '停損'}
        market_value = sum(h['shares'] * last.get(c, h['price']) for c, h in positions.items())
        books.append([{'code': c, 'name': h['name'], 'price': last.get(c, h['price']),
                       'value': h['shares'] * last.get(c, h['price']),
                       'ret': ((h['shares'] * last.get(c, h['price']) * (1 - sell_cost) + h['dividends'])
                               / h['cost'] - 1) * 100} for c, h in positions.items()])
        daily.append({'日期': day, '總資產': cash + market_value, '現金': cash, '持股市值': market_value,
                      '持股檔數': len(positions), '股利': dividend})

    holdings = []
    for code, held in positions.items():
        price = last.get(code, held['price'])
        profit = held['shares'] * price * (1 - sell_cost) + held['dividends'] - held['cost']
        holdings.append({'代碼': code, '名稱': held['name'], '買進日': held['date'], '買進價': held['price'],
                         '現價': price, '股數': held['shares'], '市值': held['shares'] * price,
                         '未實現損益': profit, '報酬率 (%)': profit / held['cost'] * 100,
                         '待賣出': code in pending_sells})
    ledger = pd.DataFrame(daily)
    if len(ledger):
        ledger = _performance(ledger.set_index('日期'), capital)
    return {'daily': ledger, 'orders': pd.DataFrame(orders), 'trades': pd.DataFrame(trades),
            'holdings': pd.DataFrame(holdings), 'skipped': pd.DataFrame(skipped),
            'waiting': pd.DataFrame(waiting), 'books': books, 'capital': capital}


def add_core(result, frame, amount, buy_cost=BUY_COST, sell_cost=SELL_COST):
    """在策略組合外，另以 amount 於第一天開盤買進 0050 並一路持有 (不再平衡)。"""
    daily = result['daily']
    if amount <= 0 or daily.empty:
        return result
    prices = frame.reindex(daily.index)
    price = float(prices['Open'].iloc[0])
    shares = int(amount / (price * (1 + buy_cost)))
    cost = shares * price * (1 + buy_cost)
    dividend = prices['Dividends'].fillna(0.0) * shares
    dividend.iloc[0] = 0.0  # 除息日當天才買進，領不到這次股利
    cash, value = amount - cost + dividend.cumsum(), prices['Close'].ffill() * shares
    ledger = daily[['總資產', '現金', '持股市值', '持股檔數', '股利']].copy()
    ledger['總資產'] += cash + value
    ledger['現金'] += cash
    ledger['持股市值'] += value
    ledger['持股檔數'] += 1
    ledger['股利'] += dividend
    capital = result['capital'] + amount
    name, last = '元大台灣50', float(value.iloc[-1]) / shares if shares else price
    profit = shares * last * (1 - sell_cost) + dividend.sum() - cost
    order = {'日期': daily.index[0], '動作': '買進', '代碼': BENCHMARK, '名稱': name, '成交價': price,
             '股數': shares, '金額': cost, '損益': np.nan, '訊號時間': pd.NaT}
    holding = {'代碼': BENCHMARK, '名稱': name, '買進日': daily.index[0], '買進價': price, '現價': last,
               '股數': shares, '市值': shares * last, '未實現損益': profit,
               '報酬率 (%)': profit / cost * 100 if cost else 0.0, '待賣出': False}
    paid = dividend.cumsum()
    books = [[{'code': BENCHMARK, 'name': name, 'price': float(value[day]) / shares if shares else price,
               'value': float(value[day]),
               'ret': ((value[day] * (1 - sell_cost) + paid[day]) / cost - 1) * 100 if cost else 0.0}, *book]
             for day, book in zip(daily.index, result['books'])]
    join = lambda row, table: pd.concat([pd.DataFrame([row]), table], ignore_index=True) if len(table) else pd.DataFrame([row])
    return {**result, 'daily': _performance(ledger, capital), 'capital': capital, 'books': books,
            'orders': join(order, result['orders']), 'holdings': join(holding, result['holdings'])}


def market_above_average(frame, window=MARKET_WINDOW):
    """0050 收盤是否站上月線；還原現金股利，避免除息被誤判為跌破。"""
    close = frame['Close'] + frame['Dividends'].cumsum()
    average = close.rolling(window).mean()
    return (close > average)[average.notna()]


def summarize(result):
    daily, trades = result['daily'], result['trades']
    if daily.empty:
        return {}
    wins = trades.loc[trades['損益'] > 0, '損益'] if len(trades) else pd.Series(dtype=float)
    losses = trades.loc[trades['損益'] <= 0, '損益'] if len(trades) else pd.Series(dtype=float)
    unrealized = result['holdings']['未實現損益'].sum() if len(result['holdings']) else 0.0
    return {
        '期末資產': daily['總資產'].iloc[-1],
        '總損益': daily['總資產'].iloc[-1] - result['capital'],
        '總報酬 (%)': daily['累積報酬 (%)'].iloc[-1],
        '已實現損益': trades['損益'].sum() if len(trades) else 0.0,
        '未實現損益': unrealized,
        '最大回撤 (%)': daily['回撤 (%)'].min(),
        '完成交易': len(trades),
        '勝率 (%)': len(wins) / len(trades) * 100 if len(trades) else float('nan'),
        '平均獲利': wins.mean() if len(wins) else float('nan'),
        '平均虧損': losses.mean() if len(losses) else float('nan'),
        '獲利因子': wins.sum() / -losses.sum() if len(losses) and losses.sum() < 0 else float('nan'),
    }


def benchmark_return(frame, calendar):
    """同期買進持有 (含現金股利，不再投入) 的累積報酬 %。"""
    frame = frame[frame.index.isin(calendar)]
    if frame.empty:
        return pd.Series(dtype=float)
    value = frame['Close'] + frame['Dividends'].cumsum()
    return (value / frame['Open'].iloc[0] - 1) * 100
