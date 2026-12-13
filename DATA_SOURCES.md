# Data Sources and Provenance

| Source | Use | Freshness | Credentials | Provenance stored |
|---|---|---|---|---|
| User CSV | Personal transactions | User-controlled | None | import hash, source, import timestamp |
| Included sample dataset (`sample_transactions.csv`) | Quick single/multi-month demo | Static | None | `demo_synthetic` |
| Included 12-month demo (`multi_month_demo.csv`) | 12-month forecasting, cash-cliff & leak demo | Static | None | `multi_month_demo` |
| yfinance / Yahoo Finance | Quotes, history, fundamentals & risk | Provider-dependent live/delayed (TTL cached) | None | provider, source, retrieval time |
| ddgs | Financial news discovery | Search-time (TTL cached) | None | provider, source, retrieval time |
| SEC EDGAR | US public-company submissions and XBRL facts | Filing-time (TTL cached) | SEC user agent | source URL, provider, retrieval time |
| FRED | US macroeconomic series | Series-dependent (TTL cached) | FRED API key | source URL, provider, retrieval time |

The application does not label static datasets as real-time. Indian market feeds are not scraped or redistributed when exchange licensing would restrict such use.
