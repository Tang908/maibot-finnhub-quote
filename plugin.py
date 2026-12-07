"""Finnhub quotes and Twelve Data daily prices for MaiBot."""

import asyncio
import math
import os
import re
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from time import monotonic

import aiohttp
from maibot_sdk import Command, Field, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .history import (
    DATE_INPUT,
    HistoryClient,
    HistoryError,
    close_result,
    market_today,
    resolve_date,
    trend_result,
)


QUOTE_URL = "https://finnhub.io/api/v1/quote"
TICKER = r"[A-Z]{1,6}(?:[.-][A-Z]{1,2})?"
CHAT_PATTERN = (
    r"\A\s*(?:\$?(?P<bare>" + TICKER + r")"
    r"|(?:麦麦[，,:：\s]*)?(?:查(?:一下|下)?\s*)?\$?"
    r"(?P<question>(?i:" + TICKER + r"))\s*(?:现在|目前|今天)?\s*"
    r"(?:的?股价(?:多少|是多少)?|多少钱|现价(?:多少|是多少)?))"
    r"\s*[?？。！!]?\s*\Z"
)
HISTORY_PREFIX = r"\A\s*(?:麦麦[，,:：\s]*)?(?:帮我\s*)?(?:查(?:一下|下)?\s*)?"
HISTORY_TICKER = rf"\$?(?ai:{TICKER})"
HISTORY_SUFFIX = r"\s*[?？。！!]?\s*\Z"
CLOSE_CHAT_PATTERN = (
    HISTORY_PREFIX
    + rf"(?:(?P<symbol>{HISTORY_TICKER})\s*(?:在\s*)?(?P<day>{DATE_INPUT})"
    + rf"|(?P<day_first>{DATE_INPUT})\s*(?:的\s*)?(?P<symbol_last>{HISTORY_TICKER}))"
    + r"\s*(?:的\s*)?收盘(?:价格|价)?\s*(?:是?多少(?:钱)?|是多少美元)?"
    + HISTORY_SUFFIX
)
TREND_CHAT_PATTERN = (
    HISTORY_PREFIX
    + rf"(?P<symbol>{HISTORY_TICKER})\s*(?:的\s*)?(?:最近|过去|近)\s*(?:30|三十)\s*天"
    + r"\s*(?:的\s*)?(?:(?:股价|收盘价?)\s*)?(?:走势|涨跌|表现)(?:怎么样|如何|多少)?"
    + HISTORY_SUFFIX
)


class FinnhubSettings(PluginConfigBase):
    __ui_label__ = "Finnhub"
    api_key: str = Field(
        default="",
        description="Finnhub API Key。也可以给 MaiBot 设置 FINNHUB_API_KEY 环境变量。",
        json_schema_extra={"input_type": "password"},
    )


class PluginSettings(PluginConfigBase):
    __ui_label__ = "插件设置"
    config_version: str = Field(default="1.1.0", description="配置版本")
    enabled: bool = Field(default=True, description="启用插件")


class TwelveDataSettings(PluginConfigBase):
    __ui_label__ = "Twelve Data"
    api_key: str = Field(
        default="",
        description="Twelve Data API Key（历史日线）。也可设置 TWELVE_DATA_API_KEY 环境变量。",
        json_schema_extra={"input_type": "password"},
    )


class QuoteConfig(PluginConfigBase):
    plugin: PluginSettings = Field(default_factory=PluginSettings)
    finnhub: FinnhubSettings = Field(default_factory=FinnhubSettings)
    twelve_data: TwelveDataSettings = Field(default_factory=TwelveDataSettings)


class QuoteError(Exception):
    """A message safe to return in chat."""


def normalize_symbol(symbol: str) -> str:
    symbol = symbol.strip().upper().removeprefix("$")
    if not re.fullmatch(TICKER, symbol):
        raise QuoteError("请输入一个美股代码，例如 AAPL 或 NVDA。")
    return symbol


def quote_number(payload: dict, key: str) -> float | int | None:
    value = payload.get(key)
    if type(value) in (float, int) and math.isfinite(value):
        return value
    return None


def format_quote(symbol: str, payload: object) -> dict:
    if not isinstance(payload, dict):
        raise QuoteError("Finnhub 返回了无法读取的行情。")
    if payload.get("error"):
        raise QuoteError("Finnhub 无法提供该行情，请检查股票代码或账户权限。")

    price = quote_number(payload, "c")
    stamp = quote_number(payload, "t")
    if price is None or price <= 0 or stamp is None or stamp <= 0:
        raise QuoteError(f"Finnhub 暂无 {symbol} 的可用报价，请核对美股代码。")
    try:
        quoted_at = datetime.fromtimestamp(stamp, tz=timezone.utc)
    except (ValueError, OSError, OverflowError):
        raise QuoteError("Finnhub 返回的行情时间无效。") from None

    change_pct = quote_number(payload, "dp")
    change_text = f"（较前收 {change_pct:+.2f}%）" if change_pct is not None else ""
    price_text = f"{price:,.4f}".rstrip("0").rstrip(".")
    clock = quoted_at.strftime("%Y-%m-%d %H:%M:%S UTC")
    return {
        "success": True,
        "symbol": symbol,
        "price": price,
        "currency": "USD",
        "change_percent": change_pct,
        "quoted_at": quoted_at.isoformat(),
        "source": "Finnhub",
        "message": f"{symbol} 最新可用报价 {price_text} USD{change_text}。\n行情时间 {clock} · Finnhub",
    }


class FinnhubQuotePlugin(MaiBotPlugin):
    config_model = QuoteConfig

    async def on_load(self) -> None:
        self._http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=8),
            trust_env=True,
        )
        self._history = HistoryClient(self._http)
        self._cache = OrderedDict()
        self._requests = deque()
        self._retry_at = 0.0

    async def on_unload(self) -> None:
        await self._http.close()

    async def on_config_update(self, scope: str, config_data: dict, version: str) -> None:
        if scope == "self":
            self._cache = OrderedDict()
            self._history.clear_cache()

    async def _request_quote(self, symbol: str, api_key: str) -> dict:
        try:
            async with self._http.get(
                QUOTE_URL,
                params={"symbol": symbol},
                headers={"X-Finnhub-Token": api_key},
                allow_redirects=False,
            ) as response:
                if response.status == 429:
                    self._retry_at = monotonic() + 60
                    raise QuoteError("Finnhub 请求达到限额，请一分钟后再试。")
                if response.status == 401:
                    raise QuoteError("Finnhub 拒绝了凭据，请检查插件中的 API Key。")
                if response.status == 403:
                    raise QuoteError("Finnhub 拒绝访问，请检查 API Key 和该股票的行情权限。")
                if response.status != 200:
                    raise QuoteError(f"Finnhub 查询失败（HTTP {response.status}），请稍后再试。")
                payload = await response.json()
        except asyncio.TimeoutError:
            raise QuoteError("查询 Finnhub 超时，请稍后再试。") from None
        except (aiohttp.ClientError, ValueError):
            raise QuoteError("无法读取 Finnhub 行情，请检查 MaiBot 到 Finnhub 的网络连接。") from None
        return format_quote(symbol, payload)

    async def _lookup(self, symbol: str) -> dict:
        symbol = normalize_symbol(symbol)
        api_key = (
            self.config.finnhub.api_key.strip()
            or os.getenv("FINNHUB_API_KEY", "").strip()
        )
        if not api_key:
            raise QuoteError("请先在「Finnhub 美股行情」插件配置里填写 Finnhub API Key。")

        cache = self._cache
        now = monotonic()
        cached = cache.get(symbol)
        if cached and cached[0] > now:
            return dict(cached[1])
        if now < self._retry_at:
            raise QuoteError("Finnhub 请求达到限额，请稍后再试。")

        while self._requests and self._requests[0] <= now - 60:
            self._requests.popleft()
        if len(self._requests) >= 55:
            raise QuoteError("查询太频繁，请稍后再试。")
        self._requests.append(now)

        result = await self._request_quote(symbol, api_key)
        cache[symbol] = (monotonic() + 10, result)
        cache.move_to_end(symbol)
        if len(cache) > 128:
            cache.popitem(last=False)
        return dict(result)

    def _history_key(self) -> str:
        api_key = (
            self.config.twelve_data.api_key.strip()
            or os.getenv("TWELVE_DATA_API_KEY", "").strip()
        )
        if not api_key:
            raise HistoryError("请先在「Finnhub 美股行情」插件的 Twelve Data 配置里填写 API Key。")
        return api_key

    @Tool(
        "get_us_stock_quote",
        description=(
            "通过 Finnhub 查询一个美国股票代码的最新可用美元报价。用户询问某只美股的"
            "现价、当日涨跌，或输入股票代码表示查价时调用。传入代码，例如 NVDA。"
            "回复请保留数据源与行情时间。闭市时可能返回上一交易时段的报价。"
            "无报价或接口错误时如实说明。"
        ),
        parameters=[
            ToolParameterInfo(
                name="symbol",
                param_type=ToolParamType.STRING,
                description="一个美股代码，例如 AAPL 或 NVDA",
                required=True,
            )
        ],
        core_tool=True,
    )
    async def get_us_stock_quote(self, symbol: str, **kwargs) -> dict:
        try:
            return await self._lookup(symbol)
        except QuoteError as error:
            return {"success": False, "message": str(error)}

    @Tool(
        "get_us_stock_close",
        description="通过 Twelve Data 查询美股某个美东交易日的不复权收盘价。回复请保留日期和来源。",
        parameters=[
            ToolParameterInfo(name="symbol", param_type=ToolParamType.STRING, description="美股代码"),
            ToolParameterInfo(
                name="trading_date",
                param_type=ToolParamType.STRING,
                description="美东日期 YYYY-MM-DD，也接受今天、昨天、前天、上周五等说法",
            ),
        ],
        core_tool=True,
    )
    async def get_us_stock_close(self, symbol: str, trading_date: str, **kwargs) -> dict:
        try:
            symbol = normalize_symbol(symbol)
            today = market_today()
            day = resolve_date(trading_date, today)
            if day >= today:
                raise HistoryError("这个美东日期的历史收盘价尚未发布。请在下一交易日查询日线。")
            if day.weekday() >= 5:
                raise HistoryError(f"{day:%Y-%m-%d}（美东）是周末，没有美股常规收盘价。")
            rows = await self._history.closes(self._history_key(), symbol, day, day, exact=True)
            if not rows:
                raise HistoryError(
                    f"Twelve Data 没有 {symbol} 在 {day:%Y-%m-%d}（美东）的收盘记录。"
                    "可能是休市、股票尚未上市或日线尚未发布。"
                )
            return close_result(symbol, day, rows[0][1])
        except (QuoteError, HistoryError) as error:
            return {"success": False, "message": str(error)}

    @Tool(
        "get_us_stock_trend_30d",
        description=(
            "通过 Twelve Data 查询一只美股最近 30 个完整自然日的收盘走势。"
            "保留实际行情日期、涨跌幅及数据来源。不用于查询当前报价。"
        ),
        parameters=[ToolParameterInfo(name="symbol", param_type=ToolParamType.STRING, description="美股代码")],
        core_tool=True,
    )
    async def get_us_stock_trend_30d(self, symbol: str, **kwargs) -> dict:
        try:
            symbol = normalize_symbol(symbol)
            today = market_today()
            start, end = today - timedelta(days=30), today - timedelta(days=1)
            rows = await self._history.closes(self._history_key(), symbol, start, end, exact=False)
            if not rows:
                raise HistoryError(f"Twelve Data 暂无 {symbol} 在最近 30 天的日线，请核对美股代码。")
            return trend_result(symbol, start, end, rows)
        except (QuoteError, HistoryError) as error:
            return {"success": False, "message": str(error)}

    async def _send_result(self, stream_id: str, result: dict) -> tuple[bool, str, bool]:
        message = result["message"]
        if not stream_id or not await self.ctx.send.text(message, stream_id):
            return False, "无法发送行情回复。", False
        return True, message, True

    @Command("stock_close_message", description="匹配指定日期的美股收盘价问句。", pattern=CLOSE_CHAT_PATTERN)
    async def stock_close_message(self, stream_id: str, matched_groups: dict, **kwargs) -> tuple[bool, str, bool]:
        symbol = matched_groups.get("symbol") or matched_groups.get("symbol_last")
        day = matched_groups.get("day") or matched_groups.get("day_first")
        if not symbol or not day or not stream_id:
            return False, "缺少股票代码、日期或聊天流 ID。", False
        return await self._send_result(stream_id, await self.get_us_stock_close(symbol, day))

    @Command("stock_trend_message", description="匹配美股近 30 天走势问句。", pattern=TREND_CHAT_PATTERN)
    async def stock_trend_message(self, stream_id: str, matched_groups: dict, **kwargs) -> tuple[bool, str, bool]:
        symbol = matched_groups.get("symbol")
        if not symbol or not stream_id:
            return False, "缺少股票代码或聊天流 ID。", False
        return await self._send_result(stream_id, await self.get_us_stock_trend_30d(symbol))

    @Command(
        "stock_quote_message",
        description="匹配单独发送的美股代码，或常见中文查价问句。",
        pattern=CHAT_PATTERN,
    )
    async def stock_quote_message(
        self, stream_id: str, matched_groups: dict, **kwargs
    ) -> tuple[bool, str, bool]:
        symbol = matched_groups.get("bare") or matched_groups.get("question")
        if not symbol or not stream_id:
            return False, "缺少股票代码或聊天流 ID。", False
        return await self._send_result(stream_id, await self.get_us_stock_quote(symbol))


def create_plugin() -> FinnhubQuotePlugin:
    return FinnhubQuotePlugin()

