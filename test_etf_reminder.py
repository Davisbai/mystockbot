import pandas as pd

from etf_reminder import entry_reminder


def frame(last, opening=None, rows=300):
    close = [100.0] * (rows - 1) + [last]
    return pd.DataFrame({'Open': close[:-1] + [opening or last], 'Close': close},
                        index=pd.bdate_range('2025-01-01', periods=rows))


def test_levels_follow_the_drop_from_the_one_year_high():
    assert entry_reminder(frame(95))[0] == 'none'
    assert entry_reminder(frame(90))[0] == 'entry'
    assert entry_reminder(frame(79))[0] == 'deep'
    assert entry_reminder(frame(79, rows=100)) is None


def test_candle_color_is_reported():
    assert '符合「買黑」' in entry_reminder(frame(85, 87))[1]
    assert '等收黑' in entry_reminder(frame(85, 84))[1]
