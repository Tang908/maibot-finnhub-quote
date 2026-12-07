# Finnhub 美股行情 · MaiBot 插件 v1.1.0

适用于 MaiBot 1.4.x。Finnhub 提供最新可用报价，Twelve Data 提供美股历史日线。插件使用 MaiBot 自带的 SDK 和 aiohttp，依赖清单声明了 Windows 上用于美东时间的 `tzdata`。

## 安装和升级

1. 停止 MaiBot。解压 ZIP，将 `maibot-finnhub-quote` 文件夹放入当前麦麦实例的 `plugins/`。如果已装旧版，把新文件覆盖到原插件目录，保留其中的 `config.toml`。确认清单路径是 `plugins/maibot-finnhub-quote/_manifest.json`。
2. 启动 MaiBot，在 WebUI 插件管理中确认「Finnhub 美股行情」已加载并启用。
3. 在插件配置中填写密钥。**Finnhub** 填 [Finnhub API Key](https://finnhub.io/register)（旧版的密钥会保留），**Twelve Data** 填 [Twelve Data Basic 免费 API Key](https://twelvedata.com/pricing)。
4. 保存后，在私聊发送 `NVDA`、`AAPL 2025-11-28 收盘价是多少？` 和 `NVDA 最近 30 天走势`，分别验证三个入口。

也可以为 MaiBot 进程设置 `FINNHUB_API_KEY` 和 `TWELVE_DATA_API_KEY` 环境变量。配置栏留空时读取对应环境变量。手动编辑配置时，在原有的 `[finnhub]` 和新增的 `[twelve_data]` 下分别填写 `api_key`。

## 聊天示例

| 发送 | 得到 |
| --- | --- |
| `NVDA`、`$AAPL` 或「麦麦，NVDA 现在多少钱？」 | Finnhub 最新可用美元报价与行情时间（UTC） |
| 「AAPL 2025-11-28 收盘价是多少？」或「AAPL 上周五收盘价」 | Twelve Data 当日不复权收盘价 |
| 「NVDA 最近 30 天走势」 | 日收盘价趋势条、区间涨跌幅、最高与最低收盘价 |

近 30 天指截至美东昨天的 30 个完整自然日。走势只采用区间内已发布的交易日数据，按拆股调整。指定日期按美东交易日查询，周末、节假日或日线尚未发布时会提示无记录。Twelve Data 的完整日线通常在下一交易日美东零点后发布。单独发股票代码时请用大写，只有大写字母的短消息也可能触发查价。

以上短句可直接匹配。其他问法可由 MaiBot 的模型调用工具；如果模型在群里没有主动回复，可使用上面的示例句式或 @ 麦麦。

Twelve Data Basic 提供每分钟 8、每天 800 个 API 积分。一次单股票日线查询使用 1 个积分，同一查询缓存 5 分钟。公开群或产品里展示数据前，请核对数据商的使用范围和再分发授权。

[美股日线数据说明](https://support.twelvedata.com/en/articles/9935903-us-stock-market-data) · [Twelve Data 套餐与授权](https://twelvedata.com/pricing) · [Finnhub 使用条款](https://finnhub.io/terms-of-service)

在 MaiBot WebUI 中可使用「从 Git 安装」，填写本仓库地址。
