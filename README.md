# My View on Stocks

本地运行的股票 dashboard：雅虎财经行情（yfinance），提供实时 / 5日 / 10日 / 15日 / 20日价格曲线，并在图上标注事件节点：财报日、美国 CPI、PPI、非农（大非农）、ADP（小非农）。后端会在后台定时刷新数据，页面也会自动轮询更新。

实时（含盘前盘后，灰色为延长时段）：

![实时价格曲线](docs/realtime.png)

10 日，图上标出 CPI、PPI：

![10日价格曲线与宏观事件](docs/range-10d.png)

页面需要本地 Python 后端才能拉雅虎数据，所以不能直接用 GitHub Pages 打开。安装方式见下面的 `./run.sh`，也可以用仓库里的 [安装 skill](.cursor/skills/my-view-on-stocks/SKILL.md)，或下载 Release 里的 zip。

## 运行

```bash
./run.sh            # 首次运行会创建 .venv 并安装依赖
# 打开 http://localhost:8000
```

可选环境变量：

- `PORT`：端口，默认 8000
- `MVS_PROXY`：访问雅虎财经使用的代理，例如 `http://127.0.0.1:<port>`。不设置时会自动读取 `HTTPS_PROXY` 等环境变量或 macOS 系统代理；设为空字符串 `MVS_PROXY=` 表示强制直连。

> 雅虎财经会拒绝中国大陆 IP 的请求（返回 403），所以需要可用的海外代理。代理不稳定时，后端会自动重试；遇到限流会暂停 90 秒，期间继续返回缓存数据。

## 数据与刷新

| 范围 | 粒度 | 后台刷新 | 页面轮询 |
| --- | --- | --- | --- |
| 实时 | 1 分钟，含盘前盘后 | 交易时段 30 秒，休市 10 分钟 | 30 秒 |
| 5日 | 5 分钟 | 5 分钟 | 5 分钟 |
| 10/15/20日 | 15 分钟（按最近 N 个交易日截取） | 5 分钟 | 5 分钟 |
| 财报日 | - | 每天 | 跟随图表 |

后台只刷新最近 30 分钟内被页面请求过的股票。自选股列表保存在浏览器的 `localStorage` 中。

## 事件日历

- **财报日**：来自 yfinance（`get_earnings_dates` 提供历史财报与 EPS，`calendar` 提供下一次财报）。
- **CPI / PPI / 非农**：来自 BLS 官方发布日程，保存在 [`backend/macro_calendar.json`](backend/macro_calendar.json)，目前覆盖 2026–2027 年。
- **ADP**：默认取非农发布日之前的那个周三 08:15 ET（页面标为“预估”）。如果 ADP 公布的实际日期不同，可以在 JSON 的 `ADP.releases` 里加入覆盖项，例如 `{"date": "2027-01-06", "period": "2026-12"}`。

### 每年更新宏观日历

1. 打开 BLS 日程页面：
   - https://www.bls.gov/schedule/news_release/cpi.htm
   - https://www.bls.gov/schedule/news_release/ppi.htm
   - https://www.bls.gov/schedule/news_release/empsit.htm
2. 把新的发布日期追加到 `macro_calendar.json` 对应的 `releases` 中（`date` 为发布日期，`period` 为数据所属月份）。
3. 不需要重启，文件修改后会自动重新加载。

## 结构

```
backend/
  main.py             FastAPI：API 与静态页面
  data.py             yfinance 拉取、缓存、限流与重试
  events.py           财报日 + 宏观事件
  scheduler.py        APScheduler 后台刷新
  macro_calendar.json BLS 发布日程
frontend/
  index.html, app.js, style.css, vendor/echarts.min.js
```

API：

- `GET /api/quote?symbols=AAPL,NVDA`
- `GET /api/history/{symbol}?range=rt|5d|10d|15d|20d`
- `GET /api/events/{symbol}?range=...`
- `GET /api/health`
