# kimp-arbitrage-bot

Initial scaffold for a kimchi-premium arbitrage bot using Bithumb spot and Binance futures.

## Strategy Assumption

The first strategy follows the position described in the project request:

- Buy spot crypto on Bithumb.
- Short the same coin size on Binance futures.
- Enter when kimchi premium is low.
- Exit when kimchi premium is higher.

That position profits when the Korean market price rises relative to the overseas price. If you want the opposite trade, the entry/exit logic must be changed before live use.

## Safety

Live trading is disabled by default in two places:

- `config/settings.yaml` must set `trading.live_trading: true`.
- `.env` must set `KIMP_LIVE_TRADING=true`.

Even then, live order placement currently raises `NotImplementedError`. This is intentional until balance checks, exchange order precision, minimum notional checks, reduce-only futures closing, and emergency shutdown logic are implemented and tested.

Do not test with real money until dry-run logs, unit tests, and exchange sandbox or testnet checks are complete.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item config/settings.example.yaml config/settings.yaml
Copy-Item .env.example .env
```

Fill `.env` with API keys and set a temporary `USD_KRW_RATE` if you do not yet have a live FX feed:

```dotenv
USD_KRW_RATE=1350
```

## Run

Fetch one state snapshot and dry-run decision:

```powershell
python -m kimp_bot.cli --once
```

Run continuously:

```powershell
python -m kimp_bot.cli
```

## Test

```powershell
python -m unittest discover
```

## Next Build Steps

1. Add reliable USD/KRW FX source.
2. Add Bithumb and Binance balance checks.
3. Add order precision and minimum notional validation.
4. Add persistent position/trade journal storage.
5. Add a dashboard or status endpoint for VPS monitoring.
6. Add live execution only after dry-run and sandbox verification.
