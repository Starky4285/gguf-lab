"""One-off look at which past results dates and company figures the free sources give (the test in engine/gap_bt.py)."""
import json
import sys
from . import news_finder as nf
from .calls import NSE, Nse

UA = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/%s?type=%s&period1=1262304000&period2=1798400000"
A = ("annualTotalDebt,annualStockholdersEquity,annualNetIncomeCommonStockholders,annualTotalAssets,annualOperatingCashFlow,"
     "quarterlyNetIncomeCommonStockholders,quarterlyTotalRevenue,quarterlyDilutedEPS,trailingMarketCap")


def main():
    nse, out = Nse(), []

    def show(name, f):
        try:
            v = f()
            out.append(f"## {name}\n{v}\n")
        except Exception as e:                         # noqa: BLE001
            out.append(f"## {name}\nFAILED {type(e).__name__} {str(e)[:300]}\n")

    def rows(url):
        def f():
            d = json.loads(nse.get(url).decode("utf-8", "replace"))
            d = d.get("data", d) if isinstance(d, dict) else d
            return f"{len(d)} rows\n" + "\n".join(json.dumps(x)[:1500] for x in d[:2])
        return f
    for a, b in (("15-01-2019", "18-01-2019"), ("22-01-2024", "24-01-2024"), ("20-10-2026", "22-10-2026")):
        r = f"from_date={a}&to_date={b}"
        show(f"results {a}", rows(f"{NSE}/api/corporates-financial-results?index=equities&{r}&period=Quarterly"))
        show(f"integrated {a}", rows(f"{NSE}/api/integrated-filing-results?index=equities&{r}&type=Integrated%20Filing-%20Financials&page=1&size=20"))
        show(f"meetings {a}", rows(f"{NSE}/api/corporate-board-meetings?index=equities&{r}"))
        show(f"announcements {a}", rows(f"{NSE}/api/corporate-announcements?index=equities&{r}"))
    show("results compare TCS", lambda: nse.get(f"{NSE}/api/results-comparision?symbol=TCS").decode()[:3000])
    for t in ("TCS.NS", "HDFCBANK.NS"):
        show("yahoo " + t, lambda t=t: json.dumps([{"type": x["meta"]["type"][0], "v": [(y["asOfDate"], y["reportedValue"]["raw"]) for y in x.get(x["meta"]["type"][0], []) if y]}
             for x in json.loads(nf.http_get(UA % (t, A), tries=2))["timeseries"]["result"]]))
    open(sys.argv[1], "w").write("\n".join(out))


main()
