"""V2.4 新增入口的测试：代码直接从 SKILL.md 抽出来跑。
离线：python3 -m unittest tests/test_v240_sources.py
联网：GSD_LIVE=1 SEC_CONTACT="名字 邮箱" python3 -m unittest tests/test_v240_sources.py
"""
import io
import json
import os
import pathlib
import re
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import requests

SKILL = pathlib.Path(__file__).resolve().parent.parent / "SKILL.md"
LIVE = os.environ.get("GSD_LIVE") == "1"


def load():
    ns = {"__name__": "gsd"}
    for block in re.findall(r"```python\n(.*?)```", SKILL.read_text(encoding="utf-8"), re.S):
        if re.search(r"^def ", block, re.M):
            exec(compile(block, "SKILL.md", "exec"), ns)
    return ns


class Resp:
    def __init__(self, body, status=200, encoding="utf-8"):
        self.content = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode(encoding)
        self.status_code, self.headers = status, {"Content-Type": "text/plain"}

    text = property(lambda self: self.content.decode("latin-1"))      # 没声明字符集时 requests 就是这样解码的

    def json(self):
        return json.loads(self.content.decode("utf-8"))

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


class Base(unittest.TestCase):
    def setUp(self):
        self.g = load()
        self.g["SEC_CONTACT"] = "unit test"
        for lim in self.g["_LIMITS"].values():
            lim._interval = 0
        self.calls = []

    def serve(self, fn):
        """fn(url, params, json_body) → Resp"""
        def get(url, params=None, **k):
            self.calls.append((url, params, None))
            return fn(url, params or {}, None)

        def post(url, params=None, json=None, **k):
            self.calls.append((url, params, json))
            return fn(url, params or {}, json)
        for name, f in (("get", get), ("post", post)):
            p = mock.patch.object(requests, name, f)
            p.start()
            self.addCleanup(p.stop)


def bars(first, n, price=10.0, vol=100):
    d0 = date.fromisoformat(first)
    return [[(d0 + timedelta(days=i)).isoformat(), str(price), str(price + 1), str(price + 2), str(price - 1), str(vol)]
            for i in range(n)]


class TencentKline(Base):
    def tencent(self, rows, key="day", quote='v_usAAPL="200~苹果~AAPL.OQ~1";', step=640, extra=False):
        def fn(url, params, body):
            if "qt.gtimg.cn" in url:
                return Resp(quote, encoding="gbk")
            code, _, a, b, n = params["param"].split(",")[:5]
            fq = "fqkline" in url
            if extra:                                               # 来源多给一根 end 之后的
                b = next((r[0] for r in rows if r[0] > b), b)
            hit = [r for r in rows if r[0] <= b and (fq or not a or r[0] >= a)][-min(int(n), step if fq else 2000):]
            return Resp({"code": 0, "data": {code: {key: hit}}})
        self.serve(fn)

    def test_field_order_and_suffix(self):
        self.tencent(bars("2026-01-01", 3))
        r = self.g["stock_kline_tencent"]("AAPL", num=2)
        self.assertEqual([x["date"] for x in r], ["2026-01-02", "2026-01-03"])
        self.assertEqual((r[0]["open"], r[0]["close"], r[0]["high"], r[0]["low"], r[0]["volume"]), (10.0, 11.0, 12.0, 9.0, 100))
        self.assertTrue(self.calls[-1][1]["param"].startswith("usAAPL.OQ,day,"))

    def test_unknown_us_ticker(self):
        self.tencent(bars("2026-01-01", 3), quote='v_pv_none_match="1";')
        with self.assertRaises(self.g["DataNotAvailable"]):
            self.g["stock_kline_tencent"]("ZZZZQ")
        self.tencent(bars("2026-01-01", 3), quote="<html>busy</html>")          # 认不出的返回不能说成「没有这只」
        with self.assertRaisesRegex(RuntimeError, "认不出") as e:
            self.g["stock_kline_tencent"]("AAPL")
        self.assertNotIsInstance(e.exception, self.g["DataNotAvailable"])

    def test_filled_holiday_rows_dropped(self):
        """休市日补的平线要去掉；指数早年真数据也没有成交量、四价相同，收盘变了就要留下"""
        flat = lambda d, p: [d, p, p, p, p, "0"]
        self.tencent([flat("2026-01-01", "10"), flat("2026-01-02", "11"), flat("2026-01-03", "11"), flat("2026-01-04", "12")])
        f = self.g["stock_kline_tencent"]
        self.assertEqual([x["date"] for x in f("^HSCE")], ["2026-01-01", "2026-01-02", "2026-01-04"])
        self.assertEqual([x["date"] for x in f("^HSCE", start="2026-01-03")], ["2026-01-04"])       # 第一天也有前收可比
        rows = bars("2026-01-01", 3)
        rows[1] = flat("2026-01-02", "11.5")
        self.tencent(rows)
        self.assertEqual([x["date"] for x in f("0700.HK")], ["2026-01-01", "2026-01-03"])

    def test_old_index_rows_go_by_checked_holidays_only(self):
        """2010 年以前的指数真数据也常没有成交量、收盘还可能和前一天一样，只删核对过的休市日"""
        flat = lambda d, p: [d, p, p, p, p, "0"]
        self.tencent([flat("1993-07-19", "868.64"), flat("1993-07-20", "868.64"), flat("1993-07-21", "887.66")]
                     + bars("2006-09-25", 1) + [flat("2006-09-26", "11.0")])
        got = [x["date"] for x in self.g["stock_kline_tencent"]("^HSCE")]
        self.assertEqual(got, ["1993-07-19", "1993-07-20", "1993-07-21", "2006-09-25"])                # 2006-09-26 来源停在前收，是错价
        self.tencent(bars("1998-08-14", 1) + [flat("1998-08-17", "11.0")] + bars("1998-08-18", 1))
        self.assertEqual([x["date"] for x in self.g["stock_kline_tencent"]("^HSI")], ["1998-08-14", "1998-08-18"])

    def test_labor_day_2009_dropped_for_us_only(self):
        self.tencent(bars("2009-09-04", 5))
        f = self.g["stock_kline_tencent"]
        self.assertNotIn("2009-09-07", [x["date"] for x in f("AAPL")] + [x["date"] for x in f("^GSPC")])
        self.assertIn("2009-09-07", [x["date"] for x in f("0700.HK")])

    def test_index_volume_is_not_returned(self):
        """这一列恒生系前些年是成交量、后来是成交额"""
        self.tencent(bars("2026-01-01", 3, vol=275000000000))
        self.assertEqual([x["volume"] for x in self.g["stock_kline_tencent"]("^HSI")], [None] * 3)

    def test_num_is_filled_after_dropping(self):
        rows = bars("2015-01-01", 3000)
        for i in range(2950, 2990):
            rows[i] = [rows[i][0], "11", "11", "11", "11", "0"]
        self.tencent(rows)
        for n in (30, 2000):
            r = self.g["stock_kline_tencent"]("0700.HK", num=n)
            self.assertEqual((len(r), r[-1]["date"], len({x["date"] for x in r})), (n, rows[-1][0], n))

    def test_qfq_paging_not_cut_short_by_dropped_bars(self):
        """被去掉的平线让一页不足 640 根时，仍要继续往前翻"""
        rows = bars("2020-01-01", 2000)
        rows[1900] = rows[1900][:1] + ["11", "11", "11", "11", "0"]
        self.tencent(rows, key="qfqday")
        r = self.g["stock_kline_tencent"]("0700.HK", start="2020-01-01", adjust="qfq")
        self.assertEqual((len(r), r[0]["date"]), (1999, "2020-01-01"))
        self.assertEqual(len({x["date"] for x in r}), 1999)

    def test_qfq_paging_not_cut_short_by_bar_after_end(self):
        """满满一页里有一根晚于 end：裁掉它不等于历史翻到头了"""
        rows = bars("2020-01-01", 2000)
        self.tencent(rows, key="qfqday", extra=True)
        r = self.g["stock_kline_tencent"]("0700.HK", start="2020-01-01", end=rows[1499][0], adjust="qfq")
        self.assertEqual((len(r), r[0]["date"], r[-1]["date"]), (1500, "2020-01-01", rows[1499][0]))

    def test_qfq_missing_or_negative_is_error(self):
        f = self.g["stock_kline_tencent"]
        self.tencent(bars("2026-01-01", 5))                            # 只回 day，没有 qfqday
        with self.assertRaisesRegex(RuntimeError, "前复权"):
            f("0700.HK", adjust="qfq")
        self.tencent(bars("2026-01-01", 5, price=0.5), key="qfqday")   # 最低价 -0.5
        with self.assertRaisesRegex(RuntimeError, "≤0"):
            f("0700.HK", adjust="qfq")

    def test_bad_bar_and_http_error(self):
        rows = bars("2026-01-01", 2)
        rows[0][3] = "1"                                               # 最高价低于最低价
        self.tencent(rows)
        with self.assertRaisesRegex(RuntimeError, "不合理"):
            self.g["stock_kline_tencent"]("0700.HK")
        self.serve(lambda *a: Resp("blocked", 403))
        with self.assertRaises(RuntimeError):
            self.g["stock_kline_tencent"]("0700.HK")

    def test_arguments(self):
        self.serve(lambda *a: self.fail("不该联网"))
        f = self.g["stock_kline_tencent"]
        for args in (("700.XX",), ("AAPL", "2026-13-01"), ("AAPL", "2026-02-01", "2026-01-01"), ("AAPL", None, None, 0),
                     ("AAPL", None, None, 10, "hfq"), ("^HSI", None, None, 10, "qfq"), ("^N225",)):
            with self.assertRaises(ValueError, msg=args):
                f(*args)


class ThsKline(Base):
    FIELDS = ["1", "7", "8", "9", "11", "13", "19"]

    def ths(self, values, code=None, only="185", market=None, fields=None, daily=()):
        def fn(url, params, body):
            c = body["code_list"][0]
            value = values if body["time_period"] != "day_1" or not daily else \
                [x for x in daily if body["begin_time"] <= x[0] <= body["end_time"]]
            q = {"code": code or c["codes"][0], "market": market or c["market"], "data_fields": fields or self.FIELDS, "value": value}
            return Resp({"status_code": 0, "data": {"quote_data": [q] if c["market"] == only and value else []}})
        self.serve(fn)

    @staticmethod
    def ms(*a):
        return int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)

    def test_market_probe_cached_and_null_close_skipped(self):
        self.ths([[self.ms(2026, 1, 5), 10, 12, 9, 11, 100, 1100], [self.ms(2026, 1, 6), 10, 12, 9, None, None, None],
                  [self.ms(2026, 1, 7), 10, 12, 9, 11.5, None, None]], only="170")
        f = self.g["stock_kline_ths"]
        r = f("IMO")
        self.assertEqual([x["date"] for x in r], ["2026-01-05", "2026-01-07"])
        self.assertEqual((r[0]["amount"], r[1]["volume"]), (1100.0, None))
        self.assertEqual(len(self.calls), 3)
        f("IMO")
        self.assertEqual(len(self.calls), 4)

    def test_wrong_code_returned_is_error(self):
        self.ths([[self.ms(2026, 1, 5), 10, 12, 9, 11, 100, 1100]], code="OTHER")
        with self.assertRaisesRegex(RuntimeError, "OTHER"):
            self.g["stock_kline_ths"]("AAPL")
        self.ths([[self.ms(2026, 1, 5), 10, 12, 9, 11, 100, 1100]], market="177")
        with self.assertRaisesRegex(RuntimeError, "177:AAPL"):
            self.g["stock_kline_ths"]("AAPL")
        self.ths([[self.ms(2026, 1, 5), 10, 12, 9, 11, 100, 1100]], fields=self.FIELDS[:5] + ["19", "13"])       # 量和额换了位置
        with self.assertRaisesRegex(RuntimeError, "列变了"):
            self.g["stock_kline_ths"]("AAPL")

    def test_intraday_window_cut_short_is_error(self):
        """第一根晚于 start：日线证明那几天有成交才是截短；刚上市、长停牌、休市都照常返回"""
        minute, day = [[self.ms(2026, 6, 1, 15), 10, 12, 9, 11, 100, 1100]], lambda d, v: [self.ms(2026, 5, d), 10, 12, 9, 11, v, 1100]
        f = self.g["stock_kline_ths"]
        self.ths(minute, daily=[day(28, 100), day(29, 100)])
        with self.assertRaisesRegex(self.g["DataNotAvailable"], "最早只给到 2026-06-01，但 2026-05-28 起就有成交"):
            f("AAPL", "5m", start="2026-03-01")
        self.assertEqual(len(f("AAPL", "5m", start="2026-05-30")), 1)
        self.ths(minute, daily=[day(28, 0)])
        self.assertEqual(len(f("AAPL", "5m", start="2026-03-01")), 1)

    def test_etf_adjust_refused(self):
        self.ths([[self.ms(2026, 1, 5), 10, 12, 9, 11, 100, 1100]], only="180")
        self.assertEqual(len(self.g["stock_kline_ths"]("2800.HK")), 1)
        with self.assertRaisesRegex(ValueError, "漏算分红"):
            self.g["stock_kline_ths"]("2800.HK", adjust="qfq")

    def test_intraday_uses_exchange_time(self):
        now = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0) - timedelta(days=1)
        self.ths([[int(now.timestamp() * 1000), 10, 12, 9, 11, 100, 1100]])
        from zoneinfo import ZoneInfo
        r = self.g["stock_kline_ths"]("AAPL", "5m")
        self.assertEqual(r[0]["date"], now.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M"))

    def test_arguments(self):
        self.serve(lambda *a: self.fail("不该联网"))
        f = self.g["stock_kline_ths"]
        for args, kw in ((("80700.HK",), {}), (("^GSPC",), {}), (("AAPL",), {"adjust": "qfq"}), (("AAPL", "1wk"), {}),
                         (("0700.HK", "5m"), {"adjust": "qfq"})):
            with self.assertRaises(ValueError, msg=args):
                f(*args, **kw)


class Others(Base):
    def test_world_index(self):
        self.serve(lambda *a: Resp({"result": {"data": [{"d": "2026-01-05", "o": "1", "h": "3", "l": "1", "c": "2", "v": "0"}]}}))
        self.assertEqual(self.g["world_index_sina"]("^ftse"), [{"date": "2026-01-05", "open": 1.0, "high": 3.0, "low": 1.0, "close": 2.0}])
        with self.assertRaises(ValueError):
            self.g["world_index_sina"]("^N225")

    def test_openfigi_batches_and_not_found(self):
        def fn(url, params, body):
            return Resp([{"warning": "No identifier found."} if j["idValue"] == "BAD" else
                         {"data": [{"figi": "F", "ticker": j["idValue"]}]} for j in body])
        self.serve(fn)
        r = self.g["map_security_ids"]([f"T{i}" for i in range(11)] + ["BAD", "t1"], exchange="US")
        self.assertEqual((len(r), r["BAD"], r["T1"][0]["ticker"], len(self.calls)), (12, [], "T1", 2))
        for bad in ({"error": "Invalid idType."}, {"warning": "Service degraded"}, {"data": []}):
            self.serve(lambda *a: Resp([bad]))
            with self.assertRaises(RuntimeError, msg=bad):
                self.g["map_security_ids"]("X")

    def test_official_get_fixed_address_and_bad_json(self):
        f, missing = self.g["official_get"], self.g["DataNotAvailable"]
        self.serve(lambda *a: Resp("not found", 404))
        with self.assertRaises(missing):
            f("https://example.org/2026-12-13.csv")
        with self.assertRaisesRegex(RuntimeError, "接口可能已变更") as e:
            f("https://example.org/api", fixed=True)
        self.assertNotIsInstance(e.exception, missing)
        self.serve(lambda *a: Resp("<html>maintenance</html>"))
        with self.assertRaisesRegex(RuntimeError, "不是 JSON"):
            f("https://example.org/api", as_json=True)

    def test_cell(self):
        f = self.g["_cell"]
        self.assertEqual([f(x) for x in ("1.5", 2, "-", ".", "*", "", None, "ND", "nan")], [1.5, 2.0] + [None] * 7)
        for bad in ("N.A.X", "1,234", "inf", "<td>"):
            with self.assertRaises(RuntimeError, msg=bad):
                f(bad)

    def ftd(self, trailer="Trailer record count 2"):
        text = ("SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE\r\n20261102|36467W109|GME|207552|GAMESTOP|24.23\r\n"
                f"20261103|084670702|BRKB|100|BERKSHIRE|.\r\n{trailer}\r\nTrailer total quantity of shares 207652\r\n")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("cnsfails.txt", text)
        links = "".join(f'<a href="/files/data/x/cnsfails{y}{m:02d}{h}.zip">' for y in range(2010, 2026) for m in range(1, 13) for h in "ab")
        links += '<a href="/files/data/other/cnsfails202611a_0.zip">'
        self.serve(lambda url, p, b: Resp(buf.getvalue()) if url.endswith(".zip") else Resp(links))

    def test_fails_to_deliver(self):
        self.ftd()
        f = self.g["fails_to_deliver"]
        r = f(["BRK.B", "GME"])
        self.assertEqual([(x["ticker"], x["fails"], x["price"], x["period"]) for x in r],
                         [("GME", 207552, 24.23, "2026-11a"), ("BRKB", 100, None, "2026-11a")])
        self.assertTrue(self.calls[-1][0].endswith("/files/data/other/cnsfails202611a_0.zip"))
        with self.assertRaises(self.g["DataNotAvailable"]):
            f("GME", "2026-12a")
        with self.assertRaisesRegex(self.g["DataNotAvailable"], "最多只有 207552 股"):      # 有记录，只是没到门槛
            f("GME", min_shares=300000)
        with self.assertRaisesRegex(self.g["DataNotAvailable"], "余额都是 0"):
            f("AAPL")
        for trailer in ("Trailer record count 3", "Trailer total 5"):
            self.ftd(trailer)
            with self.assertRaisesRegex(RuntimeError, "不完整"):
                f("GME")
        self.ftd("20261020|36467W109|GME|1|GAMESTOP|24.23\r\nTrailer record count 3")      # 文件完整，但混了别的期次
        with self.assertRaisesRegex(RuntimeError, "期次对不上"):
            f("GME")
        self.ftd("2026110X|36467W109|GME|1|GAMESTOP|24.23\r\nTrailer record count 2")
        with self.assertRaisesRegex(RuntimeError, "认不出"):
            f("GME")

    def test_bond_yields_japan_merges_history(self):
        d = date.today()
        cur = d.replace(day=1) if d.day > 1 else d
        line = lambda x, v: f"{x.year}/{x.month}/{x.day},{v},-"
        now = "Interest Rate\nDate,1Y,10Y\n" + line(cur, "1.5")
        old = "Interest Rate\nDate,1Y,10Y\n1974/9/24,10.327,-\n" + line(cur - timedelta(days=1), "1.4") + "\n" + line(cur, "9.9").replace("9.9", "1.5")
        self.serve(lambda url, p, b: Resp(old if "historical" in url else now))
        f = self.g["gov_bond_yields"]
        self.assertEqual(f("JP", last=1), [{"date": cur.isoformat(), "1Y": 1.5, "10Y": None}])
        self.assertEqual(len(self.calls), 1)                           # 当月够用就不下整份历史
        self.assertEqual(f("JP", start="1974", end="1974")[0]["1Y"], 10.327)
        self.assertEqual(len(f("JP", last=2)), 2)

    def test_bond_yields_germany_dot_and_bom(self):
        d = (date.today() - timedelta(days=2)).isoformat()
        text = "﻿BBK_SEIS_MATURITY;TIME_PERIOD;OBS_VALUE\n" + f"R10XX;{d};3.2\nR01XX;{d};.\nR10XX;2020-01-01;.\n"
        self.serve(lambda *a: Resp(text))
        r = self.g["gov_bond_yields"]("de")
        self.assertEqual((len(r), r[0]["10Y"], r[0]["1Y"]), (1, 3.2, None))

    def test_bond_yields_uk_missing_series_and_weekend_query(self):
        days = [date.today() - timedelta(days=i) for i in (5, 4)]
        line = lambda d, v: f"{d:%d %b %Y},{v},5.0,5.4\r\n"
        self.serve(lambda *a: Resp("DATE,IUDSNPY,IUDMNPY,IUDLNPY\r\n" + line(days[0], "4.7") + line(days[1], "")))
        f = self.g["gov_bond_yields"]
        self.assertEqual([x["5Y"] for x in f("UK")], [4.7, None])
        with self.assertRaises(self.g["DataNotAvailable"]):            # 只问没有数的几天：是「没数据」，不是「接口坏了」
            f("UK", start=date.today().isoformat())
        asked = datetime.strptime(self.calls[-1][1]["Datefrom"], "%d/%b/%Y").date()
        self.assertEqual(asked, date.today() - timedelta(days=20))
        self.serve(lambda *a: Resp("DATE,IUDMNPY,IUDLNPY\r\n08 Dec 2026,5.0,5.4\r\n"))
        with self.assertRaisesRegex(RuntimeError, "IUDSNPY"):
            f("UK")

    def test_bond_yields_canada_renamed_series(self):
        d = (date.today() - timedelta(days=3)).isoformat()
        obs = {f"BD.CDN.{k}.DQ.YLD": {"v": "3.5"} for k in ("2YR", "3YR", "5YR", "7YR", "10YR", "LONG")}
        self.serve(lambda *a: Resp({"observations": [dict(obs, d=d)]}))
        self.assertEqual(self.g["gov_bond_yields"]("CA")[0]["Long"], 3.5)
        obs.pop("BD.CDN.10YR.DQ.YLD")
        with self.assertRaisesRegex(RuntimeError, "10YR"):
            self.g["gov_bond_yields"]("CA")

    def test_stale_file_is_error_but_history_ok(self):
        """换了地址的旧文件照样能下载，不能把几个月前的数当最新"""
        f = self.g["financial_stress"]
        self.serve(lambda *a: Resp("Friday_of_Week,NFCI\n04/17/2020,-0.498\n"))
        with self.assertRaisesRegex(RuntimeError, "ANFCI"):
            f("chicago", start="2020")
        self.serve(lambda *a: Resp("Friday_of_Week,NFCI,ANFCI\n2020-04-17,-0.498,-0.472\n"))
        with self.assertRaisesRegex(RuntimeError, "日期写法"):
            f("chicago", start="2020")
        self.serve(lambda *a: Resp("Friday_of_Week,NFCI,ANFCI\n04/17/2020,-0.498,-0.472\n04/24/2020,-0.518,-0.49\n"))
        with self.assertRaisesRegex(RuntimeError, "停更"):
            f("chicago")
        self.assertEqual(f("chicago", start="2020-04", end="2020-04")[1]["NFCI"], -0.518)
        self.serve(lambda *a: Resp("Friday_of_Week,NFCI,ANFCI\n04/17/2020,-0.498,-0.472\n04/17/2020,-0.518,-0.49\n"))
        with self.assertRaisesRegex(RuntimeError, "重复的日期"):
            f("chicago", start="2020")

    def test_chokepoints_bom_and_missing_column(self):
        d = (date.today() - timedelta(days=8)).strftime("%Y/%m/%d")
        head = "﻿date,portid,n_total,n_tanker,n_container,n_dry_bulk,n_general_cargo,n_roro,capacity,capacity_tanker\n"
        self.serve(lambda *a: Resp(head + f"{d},chokepoint6,2,1,0,0,1,0,40608,39815\n{d},chokepoint1,49,1,1,1,1,1,1,1\n"))
        f = self.g["chokepoint_transits"]
        r = f("Hormuz")
        self.assertEqual((len(r), r[0]["date"], r[0]["total"]), (1, d.replace("/", "-"), 2))
        self.serve(lambda *a: Resp(head + f"{d},chokepoint6,,,,,,,,\n"))      # 一整行没有数，不能因为有名字就算有数据
        with self.assertRaises(RuntimeError):
            f("hormuz")
        self.serve(lambda *a: Resp('{"status":"Pending"}'))
        with self.assertRaisesRegex(RuntimeError, "缺列"):
            f("hormuz")

    def test_ofr_repo(self):
        def fn(url, p, b):
            if "metadata" in url:
                return Resp({"mnemonic": p["mnemonic"], "description": {"name": "n"}})
            return Resp([["2026-12-08", 3.9], ["2026-12-09", None], ["2026-12-10", 4.1]] if "_AR_" in p["mnemonic"]
                        else [["2026-12-08", 2e12], ["2026-12-10", 2.1e12]])
        self.serve(fn)
        self.assertEqual(self.g["us_repo_market"]("triparty", 2),
                         [{"date": "2026-12-08", "rate": 3.9, "volume_bn": 2000.0}, {"date": "2026-12-10", "rate": 4.1, "volume_bn": 2100.0}])
        f = self.g["us_repo_market"]

        def one_more(url, p, b):                                       # 成交额比利率多发布一天：仍然只给 last 行
            return fn(url, p, b) if "metadata" in url or "_AR_" in p["mnemonic"] else Resp([["2026-12-10", 2e12], ["2026-12-11", 3e12]])
        self.serve(one_more)
        self.assertEqual(f("dvp", 2), [{"date": "2026-12-10", "rate": 4.1, "volume_bn": 2000.0}, {"date": "2026-12-11", "rate": None, "volume_bn": 3000.0}])
        self.serve(lambda url, p, b: fn(url, p, b) if "metadata" in url or "_AR_" in p["mnemonic"] else Resp([["2026-12-10", None]]))
        self.assertEqual([x["rate"] for x in f("gcf", 5)], [3.9, 4.1])  # 成交额全空，利率照给
        self.serve(lambda url, p, b: fn(url, p, b) if "metadata" in url else Resp([["2020-01-02", 1.0]]))
        with self.assertRaisesRegex(RuntimeError, "超出了请求区间"):
            self.g["ofr_series"]("X", start="2026-12-01")
        self.serve(lambda url, p, b: fn(url, p, b) if "metadata" in url else Resp([["2026-11-31", 1.0]]))
        with self.assertRaisesRegex(RuntimeError, "日期写法"):
            self.g["ofr_series"]("X")
        self.serve(lambda url, p, b: fn(url, p, b) if "metadata" in url else Resp([["2026-12-09", 1.0], ["2026-12-10", "NA"]]))
        self.assertEqual(self.g["ofr_series"]("X", 1)["rows"], [{"date": "2026-12-09", "value": 1.0}])      # 空标记不占名额
        for broken in ("_TV_", "_AR_"):                                # 一侧 404 是接口坏了，不能当成「当天没公布」
            self.serve(lambda url, p, b: Resp("gone", 404) if "metadata" not in url and broken in p["mnemonic"] else fn(url, p, b))
            with self.assertRaises(RuntimeError) as e:
                f("dvp")
            self.assertNotIsInstance(e.exception, self.g["DataNotAvailable"])
        self.serve(lambda url, p, b: fn(url, p, b) if "metadata" in url else Resp([["2026-12-10", 2.0], ["2026-12-09", 1.0]]))
        self.assertEqual([r["value"] for r in self.g["ofr_series"]("X")["rows"]], [1.0, 2.0])
        self.serve(lambda *a: Resp('{"message":"Invalid mnemonic"}', 400))
        with self.assertRaises(self.g["DataNotAvailable"]):
            self.g["ofr_series"]("ZZZ")
        with self.assertRaises(RuntimeError) as e:                     # 固定编号没了是接口变了，不是「没数据」
            f("dvp")
        self.assertNotIsInstance(e.exception, self.g["DataNotAvailable"])
        self.serve(lambda *a: Resp({"error": "x"}))
        with self.assertRaisesRegex(RuntimeError, "清单格式"):
            self.g["ofr_search"]("GCF")

    def test_primary_dealer(self):
        f = self.g["primary_dealer"]
        self.serve(lambda *a: Resp({"pd": {"timeseries": [{"asofdate": "2026-11-25", "keyid": "PDPOSGST-TOT", "value": "*"},
                                                          {"asofdate": "2026-12-02", "keyid": "PDPOSGST-TOT", "value": "476960"}]}}))
        self.assertEqual([x["net_position_mn"] for x in f("treasury")], [None, 476960.0])
        with self.assertRaisesRegex(RuntimeError, "不是 PDPOSGS-B"):
            f("tbill")
        self.serve(lambda *a: Resp({"pd": {"timeseries": []}}))
        for key in ("PDPOSZZZ", "PDPOSFGS-C"):                         # 这个 C 是付息债，不是「变化」
            with self.assertRaises(self.g["DataNotAvailable"]):
                f(key)
        self.serve(lambda *a: self.fail("不该联网"))
        for key in ("PDTRGS-B", "PDPOSGST-TOTC", "PDZZZ"):             # 交易额、比上周的变化都不是持仓
            with self.assertRaises(ValueError, msg=key):
                f(key)

    def nowcast(self, n_values=4):
        cats = [{"label": "12/30"}, {"label": "12/31"}, {"vline": "true", "label": "CPI"}, {"label": "01/02"}, {"label": "02/12"}]
        return [{"chart": {"subcaption": "2026-01"}, "categories": [{"category": cats}], "dataset": [
            {"seriesname": "CPI Inflation", "data": [{"value": v} for v in ("0.1", "0.2", "0.3", "")][:n_values]},
            {"seriesname": "Actual CPI Inflation", "data": [{"value": v} for v in ("", "", "", "0.25")]}]}]

    def test_inflation_nowcast(self):
        self.serve(lambda *a: Resp(self.nowcast()))
        f = self.g["inflation_nowcast"]
        r = f("month")[0]
        self.assertEqual((r["period"], r["date"], r["cpi"], r["actual_cpi"], r["core_cpi"]), ("2026-01", "2026-02-12", 0.3, 0.25, None))
        r = f("month", as_of="2026-01-01")[0]                          # 官方数 02-12 才公布，回到元旦不能看见
        self.assertEqual((r["date"], r["cpi"], r["actual_cpi"]), ("2025-12-31", 0.2, None))
        with self.assertRaises(self.g["DataNotAvailable"]):
            f("month", as_of="2025-12-01")
        with self.assertRaises(ValueError):
            f("month", as_of="2026-01")
        self.assertEqual([x["date"] for x in f("month", history=True)], ["2025-12-30", "2025-12-31", "2026-01-02", "2026-02-12"])
        self.serve(lambda *a: Resp(self.nowcast(3)))
        with self.assertRaisesRegex(RuntimeError, "对不上"):
            f("month")

    def test_gdp_nowcast_xlsx(self):
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                       '<sheets><sheet name="Forecasts By Quarter" r:id="rId3"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId3" Target="worksheets/sheet2.xml"/></Relationships>')
            z.writestr("xl/sharedStrings.xml", f"<sst {ns}><si><t>Forecast Date</t></si><si><t>2026Q4</t></si><si><t>2027Q1</t></si></sst>")
            z.writestr("xl/worksheets/sheet2.xml", f'<worksheet {ns}><sheetData><row><c r="A6" t="s"><v>0</v></c><c r="B6" t="s"><v>1</v></c><c r="C6" t="s"><v>2</v></c></row>'
                       '<row><c r="A7"><v>46360</v></c><c r="B7"><v>2.9</v></c></row><row><c r="A8"><v>46367</v></c><c r="B8"><v>3</v></c><c r="C8"><v>2.85</v></c></row></sheetData></worksheet>')
        self.serve(lambda *a: Resp(buf.getvalue()))
        f = self.g["gdp_nowcast"]
        self.assertEqual(f(), [{"quarter": "2026-Q4", "date": "2026-12-11", "forecast": 3.0}, {"quarter": "2027-Q1", "date": "2026-12-11", "forecast": 2.85}])
        self.assertEqual(len(f(history=True)), 3)
        broken = io.BytesIO()
        with zipfile.ZipFile(buf) as a, zipfile.ZipFile(broken, "w") as b:
            for n in a.namelist():
                b.writestr(n, a.read(n).replace(b"2027Q1", b"2027Q2"))
        self.serve(lambda *a: Resp(broken.getvalue()))                 # 中间少了一个季度
        with self.assertRaisesRegex(RuntimeError, "不连续"):
            f()
        headless = io.BytesIO()
        with zipfile.ZipFile(buf) as a, zipfile.ZipFile(headless, "w") as b:
            for n in a.namelist():
                b.writestr(n, a.read(n).replace(b'<c r="C6" t="s"><v>2</v></c>', b""))
        self.serve(lambda *a: Resp(headless.getvalue()))               # 最后一季有预测值却没有表头
        with self.assertRaisesRegex(RuntimeError, "没有季度表头"):
            f()
        self.serve(lambda *a: Resp("<html>moved</html>"))
        with self.assertRaisesRegex(RuntimeError, "读不出来"):
            f()


@unittest.skipUnless(LIVE, "联网测试默认跳过，GSD_LIVE=1 打开")
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = load()
        cls.g["SEC_CONTACT"] = os.environ.get("SEC_CONTACT", cls.g["SEC_CONTACT"])

    def fresh(self, rows, days=12):
        self.assertGreater(rows[-1]["date"][:10], (date.today() - timedelta(days=days)).isoformat())

    def test_kline_agree(self):
        for s in ("0700.HK", "AAPL", "^HSI"):
            a = {x["date"]: x["close"] for x in self.g["stock_kline_tencent"](s, num=200)}
            b = {x["date"]: x["close"] for x in self.g["stock_kline_ths"](s, num=200)}
            both = set(a) & set(b)
            self.assertGreater(len(both), 190)
            self.assertFalse([(d, a[d], b[d]) for d in both if abs(a[d] / b[d] - 1) > 0.002], s)

    def test_tencent_long_history_has_no_fake_days(self):
        """腾讯的交易日要和同花顺对得上：多出来的就是休市日补的假行；早年的指数再和 Yahoo 对一遍"""
        for s, start in (("^HSI", "1989-01-01"), ("^HSCE", "1993-07-01")):
            a = {x["date"] for x in self.g["stock_kline_tencent"](s, start=start, end="2012-01-31")}
            b = {x["date"][:10] for x in self.g["stock_kline_yahoo"](s, start=start, end="2012-01-31")}
            self.assertFalse(sorted(a - b), s)                           # 多给的
            self.assertLess(len(b - a), 8, sorted(b - a))                # 少给的：来源本来就没有的几天
        for s in ("^HSI", "^HSCE", "0700.HK"):
            a = {x["date"] for x in self.g["stock_kline_tencent"](s, num=2000)}
            b = {x["date"] for x in self.g["stock_kline_ths"](s, num=2500)}
            self.assertEqual(len(a), 2000)
            b |= {"2024-06-12", "2024-06-13"}                            # 同花顺有的服务器缺这两天，它们是真交易日
            self.assertFalse(sorted(x for x in a - b if x >= min(b)), s)

    def test_nowcast_as_of_does_not_peek(self):
        r = self.g["inflation_nowcast"]("month", 2, as_of="2026-12-09")[0]
        self.assertEqual((r["period"], r["date"], r["actual_cpi"]), ("2026-11", "2026-12-09", None))
        self.assertIsNotNone(next(x for x in self.g["inflation_nowcast"]("month", 24) if x["period"] == "2026-11")["actual_cpi"])

    def test_kline_yahoo_agree(self):
        y = {x["date"]: x["adj_close"] for x in self.g["stock_kline_yahoo"]("AAPL", "1d", start="2022-01-01")}
        t = {x["date"]: x["close"] for x in self.g["stock_kline_tencent"]("AAPL", start="2022-01-01", adjust="qfq")}
        both = set(y) & set(t)
        self.assertGreater(len(both), 900)
        self.assertFalse([d for d in both if abs(y[d] / t[d] - 1) > 0.01])

    def test_world_indices(self):
        for s in self.g["_SINA_INDEX"]:
            self.fresh(self.g["world_index_sina"](s, 5))

    def test_ids_and_ftd(self):
        self.assertEqual(self.g["map_security_ids"]("037833100", "CUSIP", "US")["037833100"][0]["ticker"], "AAPL")
        self.assertGreater(len(self.g["fails_to_deliver"](min_shares=100000)), 100)
        self.assertTrue(self.g["fails_to_deliver"]("AAPL", "2023-08b"))

    def test_bonds(self):
        for c in ("JP", "UK", "DE", "CA", "NO"):
            r = self.g["gov_bond_yields"](c, 3)
            self.fresh(r)
            self.assertTrue(-2 < r[-1]["10Y"] < 20)

    def test_chokepoints(self):
        self.fresh(self.g["chokepoint_transits"]("suez", 5), 25)

    def test_funding(self):
        for v in ("triparty", "dvp", "gcf"):
            self.fresh(self.g["us_repo_market"](v, 3))
        self.fresh(self.g["primary_dealer"]("treasury", 2), 25)

    def test_stress(self):
        for s in ("ofr", "chicago"):
            self.fresh(self.g["financial_stress"](s, 2), 20)

    def test_nowcasts(self):
        for k in ("month", "year", "quarter"):
            self.assertTrue(self.g["inflation_nowcast"](k, 3))
        self.fresh(self.g["gdp_nowcast"](4))


if __name__ == "__main__":
    unittest.main()
