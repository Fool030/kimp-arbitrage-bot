# Parallax — Market-Neutral Basis

Bithumb 현물 매수와 Binance USD-M 무기한 선물 숏을 같은 수량으로 묶는 김치 프리미엄 재정거래 봇과 로컬 대시보드입니다. 김프가 진입 기준 이하일 때 양쪽을 함께 열고, 청산 기준 이상일 때 함께 닫습니다. 기본 자산은 XRP입니다.

개발 중인 개인 프로젝트입니다. 라이브 모드는 실제 자금으로 주문을 내며, 사용에 따른 책임은 사용자에게 있습니다.

## How it works

```text
KIMP (%) = (Bithumb XRP/KRW ÷ (Binance XRP/USDT × USD/KRW) - 1) × 100
```

대시보드에 크게 표시되는 김프와 저장되는 기록은 두 거래소의 최근 체결가로 계산합니다. 자동 거래는 호가로 판단합니다. 진입은 Bithumb 매도호가와 Binance 매수호가, 청산과 손절은 Bithumb 매수호가와 Binance 매도호가 기준입니다.

1. 현물·선물 호가, USD/KRW 환율, 레버리지로 자본 예산 안에서 살 수 있는 수량을 계산하고, 두 거래소 중 더 큰 주문 단위로 내림합니다.
2. Bithumb에 지정가 매수를 냅니다.
3. 실제 체결된 현물 수량만큼 Binance에 시장가 숏을 냅니다. 숏이 실패하면 방금 산 현물을 되팝니다.
4. 청산할 때는 Binance 숏을 먼저 줄이고, 줄어든 수량만큼 Bithumb 현물을 시장가로 매도합니다.

USD/KRW는 [Twelve Data](https://twelvedata.com)를 사용하고, 키가 없거나 장애가 나면 Yahoo Finance `KRW=X`, [ExchangeRate-API](https://www.exchangerate-api.com)의 일일 환율 순으로 대체합니다. Bithumb `USDT/KRW`는 괴리 관찰용이며 김프 계산에 쓰지 않습니다.

## Install

macOS 또는 Linux와 Python 3.11 이상이 필요합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
cp config/settings.example.yaml config/settings.yaml
```

`.env`에 API 키를 입력합니다.

- 모니터링만 한다면 잔고·포지션 읽기 권한이면 충분합니다. 라이브 거래에는 Bithumb 주문과 Binance Futures 주문 권한이 추가로 필요합니다. 출금 권한은 켜지 마세요.
- Bithumb API 2.0/2.1 키는 기본 설정을 그대로 쓰고, 구형 1.0 키는 `BITHUMB_API_VERSION=1.0`으로 바꿉니다.
- Twelve Data 환율을 쓰려면 `TWELVE_DATA_API_KEY`를 설정합니다.
- 텔레그램 알림을 쓰려면 `TELEGRAM_BOT_TOKEN`과 `TELEGRAM_CHAT_ID`를 모두 설정합니다. 한쪽만 설정하면 앱이 시작되지 않습니다.

## Run

```bash
kimp-dashboard
```

브라우저에서 [http://127.0.0.1:8765](http://127.0.0.1:8765)를 엽니다. 대시보드는 로컬 인터페이스에만 바인딩됩니다.

JSON 스냅샷만 한 번 출력하려면:

```bash
kimp-bot --once
```

## Live trading

라이브 주문에는 세 가지 조건이 모두 필요합니다.

1. `config/settings.yaml`의 `live_trading: true`
2. `.env`의 `KIMP_LIVE_TRADING=true` (`.env.example`의 기본값은 `false`)
3. 앱을 시작한 뒤 GUI에서 확인 문구를 입력해 세션 무장

1과 2 중 하나라도 꺼져 있으면 주문은 시뮬레이션됩니다. 둘 다 켜져 있어도 세션을 무장하지 않으면 진입, 일반 청산, 자동 거래가 차단됩니다.

| 무장 방식 | 확인 문구 | 자본 한도 |
|---|---|---|
| Arm | `ARM 10000 KRW` (현재 한도 금액) | 설정된 `max_experiment_krw` |
| Arm max | `ARM MAX` | 두 거래소 잔고로 가능한 최대 헤지. 수수료, 슬리피지, 증거금 버퍼를 뺀 값이며 설정 파일에 저장됩니다 |

라이브 전에는 GUI에 두 거래소 잔고가 모두 표시되고 오류가 없는지 확인하세요.

### Safeguards

- 현물 현금과 선물 초기 증거금의 합계는 `risk.max_experiment_krw`를 넘을 수 없습니다.
- 레버리지는 1배 또는 2배만 허용합니다.
- 자동 거래는 기본적으로 꺼져 있고, 최대 자본을 바꾸면 자동 거래와 세션 무장이 해제됩니다.
- 환율이 일일 환율이나 수동 입력값이거나, 10분보다 오래됐거나, 주말(뉴욕 시간 금요일 17시~일요일 17시)이면 자동 진입·청산·손절을 멈춥니다. 수동 주문과 강제청산은 그대로 동작합니다.
- 앱이 만들지 않은 포지션은 `Observe only`로 표시하며 주문하지 않습니다. 한쪽 거래소에만 있는 보유분도 마찬가지이며, 남아 있는 동안에는 새 헤지를 열지 않습니다. 숏 없이 남은 5,000 KRW(Bithumb 최소 주문 금액) 미만의 현물은 무시합니다.
- 출금 API는 사용하지 않습니다.

### Liquidation risk

Binance 숏의 위험을 `trading.poll_interval_seconds`마다 확인합니다. 지표 하나만 기준에 닿아도 해당 단계가 발동합니다.

| 지표 | 경고 | 강제청산 |
|---|---|---|
| 청산가까지 거리 | 20% 이하 | 5% 이하 |
| 계좌 증거금률 | 60% 이상 | 85% 이상 |
| 숏 ROE | -70% 이하 | -85% 이하 |

강제청산 단계에서는 자동 거래와 세션 무장을 해제하고 양쪽 포지션을 시장가로 닫습니다. **이 긴급 청산은 세션을 무장하지 않아도 실행됩니다.** 라이브 모드가 꺼져 있거나 외부 포지션이면 알림만 보냅니다.

## Configuration

설정은 `config/settings.yaml`에서 읽습니다. GUI에서 바꾼 값도 검증 후 이 파일에 저장됩니다. 이 파일은 Git에 포함되지 않으며 API 키는 저장되지 않습니다. 파일이나 항목이 없으면 아래 기본값이 적용됩니다.

| 항목 | 기본값 | 설명 |
|---|---|---|
| `trading.symbol` | `XRP` | 거래 자산. 포지션이 있으면 변경할 수 없습니다 |
| `trading.order_amount_krw` | 9000 | 거래당 자본 예산 (현물 현금 + 선물 증거금) |
| `trading.entry_kimp_below_pct` | 0 | 진입 김프 상한 (%) |
| `trading.exit_kimp_above_pct` | 1.5 | 청산 김프 하한 (%) |
| `trading.stop_loss_enabled` | `true` | 손절 사용 여부 |
| `trading.stop_loss_kimp_below_pct` | -1.5 | 손절 김프 (%) |
| `trading.leverage` | 2 | Binance 레버리지 |
| `trading.max_slippage_bps` | 40 | 허용 슬리피지 (bps) |
| `risk.max_experiment_krw` | 10000 | 총자본 상한 |
| `risk.max_daily_entries` | 3 | 하루 최대 진입 횟수 |
| `performance.test_mode` | `false` | 고정 초기 자본 기준 ROE 사용 여부 |
| `performance.initial_capital_krw` | 20000 | 테스트 모드의 초기 자본 |

강제청산 기준은 `risk.liquidation_*`, `risk.margin_ratio_*`, `risk.short_roe_*`에서 바꿉니다.

## P&L and ROE

```text
Gross P&L = Bithumb spot P&L + Binance short P&L
          = Kimchi-basis P&L + FX P&L
Net P&L   = Gross P&L - estimated round-trip fees
```

위 식은 손익의 원인을 설명하는 모델값입니다. 라이브 거래의 확정 수익은 실제 잔고 변화로 계산하며, 환율 손익은 따로 기록합니다.

```text
Strategy P&L = Bithumb 평가액 변화 + Binance USDT 잔고 변화 × 진입 USD/KRW
Trade ROE    = Strategy P&L ÷ (현물 투입금 + 선물 초기 증거금)
```

- 전체 수익률은 거래별 ROE를 복리로 연결합니다. 테스트 모드에서는 테스트 모드로 청산한 거래만 집계해 누적 손익을 초기 자본으로 나눕니다.
- 같은 자본을 같은 기간 S&P 500에 투자한 결과와 비교합니다. 환율, 배당, 거래비용은 반영하지 않습니다.
- 시뮬레이션 거래는 수익률에서 제외됩니다.
- 거래 내역은 `data/trading_logs.json`, 관리 중인 포지션은 `data/managed_position.json`, 1분 간격의 김프와 계산에 쓴 가격·환율 기록은 `data/premium_history.jsonl`에 저장됩니다. 김프 기록은 자동으로 지우지 않으며 대시보드는 최근 24시간만 표시합니다. `data/`는 Git에 포함되지 않습니다.

## Telegram notifications

알림은 발신 전용이며 봇으로 명령을 받지 않습니다.

- 헤지 체결과 청산 상세
- 청산 위험 경고와 강제청산 결과
- 자동 거래 시작·중지, 자동 거래 중 1시간 간격 요약
- 세션 무장·해제, 외부 포지션 감지, 서비스 시작·종료
- 시장 데이터, 계좌, 주문 오류

## Project structure

```text
config/                   거래·위험·성과 설정 예시
src/kimp_bot/
  web.py, cli.py          대시보드 서버와 CLI
  service.py              시세 폴링, 상태 관리, 자동 거래
  core.py                 김프·손익 계산과 진입·청산 판단
  risk.py, liquidation.py 주문 수량 계산과 청산 위험 평가
  execution.py            두 거래소 주문 실행과 실패 시 복구
  exchanges.py            Bithumb·Binance 클라이언트
  performance.py          ROE와 S&P 500 비교
  premium_history.py      김프·가격·환율 기록 저장
  static/                 대시보드 프런트엔드
tests/                    Python·JavaScript 테스트
```

## Test

테스트는 가짜 거래소 객체만 사용하며 실제 주문을 보내지 않습니다. 프런트엔드 테스트에는 Node.js 20 이상이 필요합니다.

```bash
python -m pytest -q
ruff check src tests
ruff format --check src tests
node --test tests/*.test.mjs
```
