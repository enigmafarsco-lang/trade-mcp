"""تست آفلاین: فید جعلی، کندل جعلی. قبل از فرستادن به کاربر."""
import sys, types
from datetime import datetime, timedelta
sys.path.insert(0, "/home/user/trade-mcp/scripts")
sys.path.insert(0, "/home/user/trade-mcp/src")

import true_replay as tr

# ── فید جعلی: ۳ روز کندل M1 می‌دهد، با بازه‌ی تاریخی درست ──
class FakeFeed:
    symbol = "TEST_i"
    def __init__(self, now):
        self.now = now
        self.calls = []
    def _call(self, name, args):
        self.calls.append((name, args))
        if name == "get_time_information":
            return {"trade_server_time": self.now.isoformat()}
        if name == "get_chart_history":
            f = datetime.fromisoformat(args["datetime_from"])
            d = f
            out = []
            px = 1000.0
            i = 0
            while d < datetime.fromisoformat(args["datetime_to"]):
                # فقط روزهای قبل از «الان»
                if d < self.now:
                    out.append({"time": d.isoformat(), "open": px,
                                "high": px + 1.5, "low": px - 1.5,
                                "close": px + (1 if i % 3 else -1),
                                "tick_volume": 50})
                    px += (0.4 if i % 5 else -0.3)
                d += timedelta(minutes=1); i += 1
            return {"candles": out}
        raise RuntimeError(name)

now = datetime(2026, 12, 4, 20, 0, 0)
feed = FakeFeed(now)

# ۱) fetch_range یک بازه‌ی مشخص می‌گیرد
bars = tr.fetch_range(feed, "M1", datetime(2026,12,2), datetime(2026,12,3))

assert len(bars) == 1440, len(bars)

# ۲) هر کندل خواسته‌شده در بازه باشد


# ۳) server_now
sn = tr.server_now(feed)

assert sn == now, sn

# ۴) _clock_day
d = tr._clock_day(2, now)

assert d == datetime(2026,12,2,0,0,0), d


