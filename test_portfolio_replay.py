import datetime as dt
import unittest

import pandas as pd

import portfolio_replay as p


def push(stamp, rows):
    body = '\n'.join(f'{n} ({c})\n📅 買入日期: 2026-01-01\n💰 成本: 1.0 ➔ 現價: {v}\n🔥 報酬率: 0%\n' for n, c, v in rows)
    return f'\n[{stamp}] 推播紀錄 (成功發送 1/1 段)\n📌 【長期監控清單】\n{body or "目前無持股標的"}\n'


def bars(*rows):
    return pd.DataFrame(rows, columns=['Open', 'High', 'Low', 'Close', 'Dividends'],
                        index=pd.bdate_range('2026-01-05', periods=len(rows)))


def event(stamp, side, code='1111'):
    return {'time': dt.datetime.fromisoformat(stamp), 'code': code, 'name': code, 'side': side}


class ReplayTests(unittest.TestCase):
    def run_sim(self, events, frame, **kw):
        kw = {'capital': 1000, 'allocation': 1, 'max_positions': 1, 'buy_cost': 0, 'sell_cost': 0, **kw}
        return p.simulate(events, {'1111': frame}, frame.index, **kw)

    def test_snapshots_become_events_and_initial_holdings_are_optional(self):
        text = (push('2026-01-06 20:00:00', [('乙', '2222', 5)])
                + push('2026-01-05 20:00:00', [('甲', '1111', 10)]) + push('2026-01-07 20:00:00', []))
        snaps, quotes = p.parse_push_log(text)
        got = [(e['side'], e['code']) for e in p.build_events(snaps)]
        self.assertEqual(got, [('SELL', '1111'), ('BUY', '2222'), ('SELL', '2222')])
        self.assertEqual(p.build_events(snaps, include_initial=True)[0]['side'], 'BUY')
        self.assertEqual(len(quotes), 2)

    def test_evening_signal_fills_next_open_and_premarket_same_day(self):
        frame = bars((10, 11, 9, 10, 0), (20, 21, 19, 20, 0), (30, 31, 29, 30, 0))
        night = self.run_sim([event('2026-01-05T22:00:00', 'BUY')], frame)
        self.assertEqual(night['orders'].iloc[0]['成交價'], 20)
        early = self.run_sim([event('2026-01-06T07:00:00', 'BUY')], frame)
        self.assertEqual(early['orders'].iloc[0]['成交價'], 20)
        noon = self.run_sim([event('2026-01-06T12:00:00', 'BUY')], frame)
        self.assertEqual(noon['orders'].iloc[0]['成交價'], 30)

    def test_profit_includes_dividend_and_reconciles_with_equity(self):
        frame = bars((10, 10.5, 9, 10, 0), (10, 11, 9, 10, 0), (10, 11, 9, 10, 1), (12, 13, 11, 12, 0))
        r = self.run_sim([event('2026-01-05T22:00:00', 'BUY'), event('2026-01-07T22:00:00', 'SELL')], frame,
                         buy_cost=.0008, sell_cost=.0038)
        m = p.summarize(r)
        self.assertAlmostEqual(m['總損益'], r['trades']['損益'].sum())
        self.assertAlmostEqual(r['trades'].iloc[0]['損益'], 99 * 12 * .9962 + 99 - 99 * 10 * 1.0008)

    def test_limit_up_lock_blocks_buy_and_limit_down_delays_sell(self):
        up = bars((10, 10, 10, 10, 0), (11, 11, 11, 11, 0))
        r = self.run_sim([event('2026-01-05T22:00:00', 'BUY')], up)
        self.assertTrue(r['orders'].empty)
        self.assertIn('漲停', r['skipped'].iloc[0]['原因'])
        down = bars((10, 11, 9, 10, 0), (10, 11, 9, 10, 0), (9, 9, 9, 9, 0), (8, 9, 8, 8, 0))
        r = self.run_sim([event('2026-01-05T22:00:00', 'BUY'), event('2026-01-06T22:00:00', 'SELL')], down)
        self.assertEqual(r['trades'].iloc[0]['賣出價'], 8)

    def test_latest_signal_waits_and_position_limit_is_reported(self):
        frame = bars((10, 11, 9, 10, 0), (10, 11, 9, 10, 0))
        r = p.simulate([event('2026-01-05T22:00:00', 'BUY'), event('2026-01-05T22:00:00', 'BUY', '2222'),
                        event('2026-01-06T22:00:00', 'SELL')],
                       {'1111': frame, '2222': frame}, frame.index, allocation=.1, max_positions=1)
        self.assertEqual(len(r['waiting']), 1)
        self.assertEqual(r['skipped'].iloc[0]['原因'], '已達持股上限')

    def test_unadjusted_split_is_repaired_but_normal_moves_are_kept(self):
        rows = [(100, 101, 99, 100, 0)] * 6 + [(5.2, 5.3, 5, 5.1, 0), (5.6, 5.6, 5.6, 5.6, 0)]
        fixed, dates = p.repair_splits(bars(*rows))
        self.assertEqual(len(dates), 1)
        self.assertAlmostEqual(fixed['Close'].iloc[5], 5)
        self.assertAlmostEqual(fixed['Open'].iloc[6], 5.2)
        normal = bars(*[(10, 11, 9, 10, 0)] * 6, (9, 9, 9, 9, 0))
        self.assertEqual(p.repair_splits(normal)[1], [])

    def test_gap_limit_and_stop_loss_only_apply_when_enabled(self):
        gap = bars((10, 10, 9, 10, 0), (10.3, 11, 10, 10.5, 0))
        buy = [event('2026-01-05T22:00:00', 'BUY')]
        self.assertEqual(len(self.run_sim(buy, gap)['orders']), 1)
        blocked = self.run_sim(buy, gap, max_gap=.02)
        self.assertTrue(blocked['orders'].empty)
        self.assertIn('開高', blocked['skipped'].iloc[0]['原因'])
        fall = bars((10, 10, 9, 10, 0), (10, 10, 9, 9.3, 0), (9.3, 9.4, 9, 9.1, 0), (8.9, 9, 8, 8, 0))
        self.assertTrue(self.run_sim(buy, fall)['trades'].empty)
        trade = self.run_sim(buy, fall, stop_loss=.08)['trades'].iloc[0]
        self.assertEqual((trade['賣出價'], trade['賣出原因']), (8.9, '停損'))

    def test_market_filter_uses_only_the_previous_close(self):
        frame = bars((10, 10, 9, 10, 0), (10, 10, 9, 10, 0), (10, 10, 9, 10, 0))
        buy = [event('2026-01-06T22:00:00', 'BUY')]
        for flags, bought in (((True, False, True), 0), ((False, True, False), 1)):
            r = self.run_sim(buy, frame, market=pd.Series(flags, index=frame.index))
            self.assertEqual(len(r['orders']), bought)
        trend = p.market_above_average(bars(*[(10, 10, 10, 10 + i, 0) for i in range(5)]), 3)
        self.assertEqual((len(trend), trend.all()), (3, True))

    def test_core_holding_adds_up_and_receives_later_dividends(self):
        frame = bars((10, 11, 9, 10, 5), (10, 11, 9, 11, 0), (11, 12, 9, 12, 1))
        r = p.add_core(self.run_sim([], frame, capital=500), frame, 500, buy_cost=0, sell_cost=0)
        m = p.summarize(r)
        self.assertEqual((r['capital'], m['總損益'], m['未實現損益']), (1000, 150, 150))
        self.assertEqual(r['daily']['現金'].iloc[-1], 550)
        self.assertEqual([len(book) for book in r['books']], [1, 1, 1])

    def test_ex_dividend_drop_is_not_a_stop_loss(self):
        frame = bars((10, 10, 9, 10, 0), (10, 10, 9, 10, 0), (9, 9.2, 9, 9.1, 1), (9, 9.2, 9, 9.1, 0))
        r = self.run_sim([event('2026-01-05T22:00:00', 'BUY')], frame, stop_loss=.08)
        self.assertTrue(r['trades'].empty)

    def test_segments_compound_to_total_return(self):
        frame = bars((10, 11, 9, 10, 0), (10, 13, 9, 12, 0), (12, 13, 9, 9, 0), (9, 12, 9, 11, 0))
        r = self.run_sim([event('2026-01-05T22:00:00', 'BUY')], frame)
        parts = p.segment_returns(r, [(dt.date(2026, 1, 1), 'a'), (dt.date(2026, 1, 7), 'b')],
                                  p.benchmark_return(frame, frame.index))
        self.assertEqual(len(parts), 2)
        self.assertAlmostEqual((1 + parts['報酬 (%)'] / 100).prod(), 1 + p.summarize(r)['總報酬 (%)'] / 100)
        self.assertAlmostEqual((1 + parts['同期 0050 (%)'] / 100).prod(), 1.1)

    def test_player_embeds_safely(self):
        from replay_dashboard import player_data, player_html
        frame = bars((10, 11, 9, 10, 0), (10, 11, 9, 10, 0))
        bad = event('2026-01-05T22:00:00', 'BUY') | {'name': '</script>'}
        days = player_data(self.run_sim([bad], frame), p.benchmark_return(frame, frame.index))
        self.assertEqual(days[1]['h'][0]['k'], '1111')
        self.assertEqual(player_html(days).count('</script>'), 1)


if __name__ == '__main__':
    unittest.main()
