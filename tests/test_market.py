import asyncio

import httpx

from app.market import fetch_price_series, parse_yahoo_chart

FIXTURE = {
    "chart": {
        "result": [
            {
                "meta": {
                    "currency": "CAD",
                    "regularMarketPrice": 110.0,
                    "previousClose": 100.0,
                },
                "indicators": {
                    "quote": [
                        {
                            "open": [99.0, 100.0, None],
                            "high": [101.0, 102.0, None],
                            "low": [98.0, 99.0, None],
                            "close": [100.0, 101.0, None],
                            "volume": [1000, 1500, None],
                        }
                    ]
                },
            }
        ],
        "error": None,
    }
}


def test_parse_yahoo_chart_applies_live_price_and_skips_null_bars():
    series = parse_yahoo_chart(FIXTURE, "vfv.to")
    assert series.symbol == "VFV.TO"
    assert series.currency == "CAD"
    assert series.closes == [100.0, 110.0]
    assert series.highs[-1] == 110.0
    assert series.previous_close == 100.0
    assert series.volumes == [1000.0, 1500.0]


def test_chart_previous_close_is_not_used_as_yesterday():
    """range=1y chartPreviousClose is the start of the window, not the prior session."""
    from datetime import datetime, timezone

    dec_24 = int(datetime(2026, 12, 24, 14, 30, tzinfo=timezone.utc).timestamp())
    dec_28 = int(datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc).timestamp())
    market_time = int(datetime(2026, 12, 28, 16, 20, tzinfo=timezone.utc).timestamp())
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": "USD",
                        "regularMarketPrice": 343.48,
                        "previousClose": None,
                        "chartPreviousClose": 273.4,
                        "regularMarketTime": market_time,
                        "regularMarketVolume": 6636915,
                        "exchangeTimezoneName": "America/New_York",
                    },
                    "timestamp": [dec_24, dec_28],
                    "indicators": {
                        "quote": [
                            {
                                "high": [346.0, 344.0],
                                "low": [340.0, 341.0],
                                "close": [345.67, 343.40],
                                "volume": [1000, 2000],
                            }
                        ]
                    },
                }
            ]
        }
    }
    series = parse_yahoo_chart(payload, "AAPL")
    assert series.previous_close == 345.67
    assert series.closes[-1] == 343.48
    assert series.volumes[-1] == 6636915
    one_day = (series.closes[-1] - series.previous_close) / series.previous_close * 100
    assert one_day < 0
    assert abs(one_day) < 2


def test_live_quote_appends_a_bar_when_today_is_missing():
    from datetime import datetime, timezone

    dec_24 = int(datetime(2026, 12, 24, 14, 30, tzinfo=timezone.utc).timestamp())
    dec_28_open = int(datetime(2026, 12, 28, 15, 0, tzinfo=timezone.utc).timestamp())
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": "USD",
                        "regularMarketPrice": 350.0,
                        "chartPreviousClose": 200.0,
                        "regularMarketTime": dec_28_open,
                        "regularMarketVolume": 500,
                        "exchangeTimezoneName": "America/New_York",
                    },
                    "timestamp": [dec_24],
                    "indicators": {
                        "quote": [{"high": [346.0], "low": [340.0], "close": [345.67], "volume": [1000]}]
                    },
                }
            ]
        }
    }
    series = parse_yahoo_chart(payload, "AAPL")
    assert series.previous_close == 345.67
    assert series.closes == [345.67, 350.0]
    assert series.volumes[-1] == 500


def test_fetch_price_series_uses_yahoo_chart_endpoint():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "query1.finance.yahoo.com"
        assert request.url.path.endswith("/VFV.TO")
        assert request.url.params["interval"] == "1d"
        assert request.url.params["range"] == "1y"
        return httpx.Response(200, json=FIXTURE)

    async def _run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await fetch_price_series("VFV.TO", client=client)

    series = asyncio.run(_run())
    assert series.closes[-1] == 110.0
    assert series.source == "yahoo_finance"
