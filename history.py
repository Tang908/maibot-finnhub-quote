"""Daily US stock prices from Twelve Data."""

import asyncio
import math
import re
from collections import OrderedDict, deque
from datetime import date, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

import aiohttp


HISTORY_URL = "https://api.twelvedata.com/time_series"
DATE_INPUT = (
    r"(?:[0-9]{4}(?:-[0-9]{1,2}-|/[0-9]{1,2}/)[0-9]{1,2}"
    r"|[0-9]{4}年[0-9]{1,2}月[0-9]{1,2}[日号]"
    r"|今天|昨天|前天|上(?:周|星期)[一二三四五六日天])"
)


class HistoryError(Exception):
    """A message safe to return in chat."""


def market_today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


def resolve_date(value: str, today: date) -> date:
    value = value.strip()
    relative_days = {"今天": 0, "昨天": 1, "前天": 2}
    if value in relative_days:
        return today - timedelta(days=relative_days[value])

    last_week = re.fullmatch(r"上(?:周|星期)([一二三四五六日天])", value)
    if last_week:
        weekday = "一二三四五六日".index(last_week[1].replace("天", "日"))
        return today - timedelta(days=today.weekday() + 7 - weekday)

    if re.fullmatch(DATE_INPUT, value):
        try:
            return date(*(int(part) for part in re.findall(r"[0-9]+", value)))
        except (ValueError, TypeError):
            pass
    raise HistoryError("请给出有效日期，例如 2025-11-28、2025年11月28日或上周五。")


def read_closes(payload: dict, start: date, end: date) -> list[tuple[date, float]]:
    meta = payload.get("meta")
    if isinstance(meta, dict) and meta.get("currency") not in (None, "USD"):
        raise HistoryError("Twelve Data 返回的行情币种不是 USD。")
    values = payload.get("values")
    if not isinstance(values, list):
        raise HistoryError("Twelve Data 返回了无法读取的日线。")

    closes = {}
    for bar in values:
        try:
            day = date.fromisoformat(bar["datetime"])
            value = float(bar["close"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if start <= day <= end and math.isfinite(value) and value > 0:
            closes[day] = value
    return sorted(closes.items())


def price_text(price: float) -> str:
    return f"{price:,.4f}".rstrip("0").rstrip(".")


def close_result(symbol: str, day: date, close: float) -> dict:
    return {
        "success": True,
        "symbol": symbol,
        "date": day.isoformat(),
        "close": close,
        "currency": "USD",
        "source": "Twelve Data",
        "message": (
            f"{symbol} {day:%Y-%m-%d} 收盘价 {price_text(close)} USD"
            "（不复权）。\n美东交易日 · Twelve Data"
        ),
    }


def trend_result(
    symbol: str, start: date, end: date, closes: list[tuple[date, float]]
) -> dict:
    first_day, first = closes[0]
    last_day, last = closes[-1]
    low = min(price for _, price in closes)
    high = max(price for _, price in closes)
    price_range = high - low
    levels = "▁▂▃▄▅▆▇█"
    sparkline = (
        "".join(levels[round((price - low) / price_range * 7)] for _, price in closes)
        if price_range
        else "▄" * len(closes)
    )
    change = (last / first - 1) * 100 if len(closes) > 1 else None
    summary = f"区间涨跌 {change:+.2f}%" if change is not None else "仅有一个交易日数据"
    return {
        "success": True,
        "symbol": symbol,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "closes": [{"date": day.isoformat(), "close": price} for day, price in closes],
        "change_percent": change,
        "currency": "USD",
        "source": "Twelve Data",
        "message": (
            f"{symbol} 近 30 天收盘走势（{start:%Y-%m-%d} 至 {end:%Y-%m-%d}）\n"
            f"{sparkline}\n"
            f"{first_day:%m-%d} {price_text(first)} → {last_day:%m-%d} {price_text(last)} USD"
            f"（{len(closes)} 个交易日，{summary}）\n"
            f"最低／最高收盘价 {price_text(low)}／{price_text(high)} USD\n"
            "美东交易日 · 按拆股调整 · Twelve Data"
        ),
    }


class HistoryClient:
    def __init__(self, http: aiohttp.ClientSession) -> None:
        self._http = http
        self._cache: OrderedDict[tuple, tuple[float, list[tuple[date, float]]]] = OrderedDict()
        self._requests: deque[float] = deque()
        self._retry_at = 0.0

    def clear_cache(self) -> None:
        self._cache = OrderedDict()

    async def _request(self, api_key: str, params: dict) -> dict:
        try:
            async with self._http.get(
                HISTORY_URL,
                params=params,
                headers={"Authorization": f"apikey {api_key}"},
                allow_redirects=False,
            ) as response:
                status = response.status
                try:
                    payload = await response.json()
                except (aiohttp.ContentTypeError, ValueError):
                    payload = None
        except asyncio.TimeoutError:
            raise HistoryError("查询 Twelve Data 超时，请稍后再试。") from None
        except (aiohttp.ClientError, ValueError):
            raise HistoryError("无法连接 Twelve Data，请检查 MaiBot 的网络连接。") from None

        code = str(payload.get("code", status)) if isinstance(payload, dict) else str(status)
        if status == 429 or code == "429":
            self._retry_at = monotonic() + 60
            raise HistoryError("Twelve Data 已达到调用额度，请稍后再试或查看账户剩余额度。")
        if status == 401 or code == "401":
            raise HistoryError("Twelve Data 拒绝了凭据，请检查插件里的 API Key。")
        if status == 403 or code == "403":
            raise HistoryError("Twelve Data 拒绝访问，请检查账户的美股日线权限。")
        if status == 404 or code == "404":
            return {"values": []}
        if isinstance(payload, dict) and payload.get("status") == "error":
            # Some no-data responses use HTTP 200 with a provider error code.
            detail = str(payload.get("message", "")).lower()
            if "no data" in detail or "no time series" in detail:
                return {"values": []}
            raise HistoryError("Twelve Data 无法提供该日线，请核对股票代码和日期。")
        if status != 200:
            raise HistoryError(f"Twelve Data 查询失败（HTTP {status}），请稍后再试。")
        if not isinstance(payload, dict):
            raise HistoryError("Twelve Data 返回了无法读取的日线。")
        return payload

    async def closes(
        self, api_key: str, symbol: str, start: date, end: date, *, exact: bool
    ) -> list[tuple[date, float]]:
        cache = self._cache
        key = (symbol, start, end, exact)
        now = monotonic()
        cached = cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
        if now < self._retry_at:
            raise HistoryError("Twelve Data 暂时限流，请稍后再试。")

        while self._requests and self._requests[0] <= now - 60:
            self._requests.popleft()
        if len(self._requests) >= 8:
            raise HistoryError("日线查询太频繁，请稍后再试。")
        self._requests.append(now)

        params = {"symbol": symbol, "interval": "1day", "country": "US"}
        if exact:
            params.update(date=start.isoformat(), adjust="none")
        else:
            # Use the following midnight as the upper bound, then filter server rows locally.
            params.update(
                start_date=start.isoformat(),
                end_date=(end + timedelta(days=1)).isoformat(),
                adjust="splits",
            )
        result = read_closes(await self._request(api_key, params), start, end)
        cache[key] = (monotonic() + 300, result)
        cache.move_to_end(key)
        if len(cache) > 128:
            cache.popitem(last=False)
        return result

