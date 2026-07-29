# Parallax — Market-Neutral Basis

Bithumb 현물 매수와 Binance USD-M 선물 숏을 같은 수량으로 묶는 김치 프리미엄 재정거래 대시보드입니다. 기본 자산은 XRP이며, 진입 기준은 0%, 청산 기준은 1.5%, Binance 레버리지는 2배입니다.

## Safety contract

신규 거래에 투입되는 **Bithumb 현물 현금 + Binance 예상 초기 증거금의 합계**는 `risk.max_experiment_krw`에 설정한 자본 한도를 넘을 수 없습니다. 예를 들어 10,000 KRW 한도·주문 예산과 2배 레버리지에서는 시장 상황에 따라 대략 현물 6,667 KRW와 선물 증거금 3,333 KRW로 나뉩니다.

- 설정 파일과 GUI 모두 사용자가 지정한 최대 자본보다 큰 주문 예산을 거부합니다.
- 현재 현물 호가, 선물 호가, USD/KRW 환율과 레버리지로 두 다리의 자본 사용량을 합산해 원시 XRP 수량을 계산합니다.
- Bithumb 현물 수량 단위와 Binance 선물 계약을 XRP로 환산한 수량 단위 중 더 큰 값을 사용해 원시 수량을 내림 처리합니다. 예를 들어 원시 수량이 `4.9875 XRP`이고 Binance 주문 단위가 `0.1 XRP`라면 양쪽 주문 목표는 `4.9 XRP`입니다.
- Bithumb는 현물 다리의 금액 상한을 보장하는 지정가 매수를 사용합니다.
- Bithumb가 목표 수량을 완전히 체결하면 Binance에도 동일한 XRP 수량으로 숏을 냅니다. 부분 체결이면 실제 현물 체결 수량만 헤지합니다.
- Binance 숏 실패 시 이번에 산 현물만 즉시 되팔도록 보상합니다.
- Binance 시장가 응답에 평균 체결가가 없으면 주문 상세를 다시 조회하고, 체결금액과 수량으로 평균가를 역산합니다. 가격을 끝내 확인할 수 없으면 당시 시세를 추정 진입가로 기록해 체결된 거래가 managed 상태에서 누락되지 않게 합니다.
- Binance 레버리지는 1배 또는 2배만 허용합니다.
- 기존 계좌 포지션은 자동으로 찾아도 `External / Observe only`로 분류하며, 앱이 청산하거나 증액하지 않습니다.
- 출금 API는 사용하지 않습니다.

라이브 주문에는 세 가지 조건이 모두 필요합니다.

1. `config/settings.yaml`의 `live_trading: true`
2. `.env`의 `KIMP_LIVE_TRADING=true`
3. 프로세스를 시작한 뒤 GUI에서 현재 최대 자본을 포함한 문구(예: `ARM 10000 KRW`)로 세션 무장

첫 두 라이브 스위치 중 하나라도 꺼져 있으면 주문은 시뮬레이션됩니다. 두 스위치가 모두 켜진 라이브 모드에서 세션을 무장하지 않으면 신규 진입·일반 청산·자동 거래가 차단됩니다. 단, 앱이 관리하는 포지션이 강제청산 위험 구간에 진입한 경우의 긴급 위험 축소 청산은 세션 무장 상태와 무관하게 시도합니다. 자동 거래는 기본적으로 꺼져 있습니다.

주문 금액은 거래소에 그대로 전송하는 원화 주문액이 아니라 **현물 현금과 선물 증거금을 합친 자본 예산**입니다. 실제 API 주문은 위 예산에서 계산하고 거래소 수량 단위로 내림한 XRP 수량을 기준으로 전송됩니다. 수량 내림으로 사용하지 않은 예산은 추가 주문에 사용하지 않습니다.

GUI의 **Arm maximum**은 `ARM MAX` 확인 후 `Bithumb KRW로 매수 가능한 현물 수량`과 `Binance 담보 × USD/KRW × 레버리지로 숏 가능한 수량` 중 더 작은 쪽에 동일 수량 헤지를 맞춥니다. 예를 들어 Bithumb에 90,000 KRW, Binance에 원화 환산 50,000 KRW가 있고 레버리지가 2배라면 두 거래소의 명목가치 한도는 각각 약 90,000 KRW와 100,000 KRW이므로 최대 헤지는 Bithumb 쪽 약 90,000 KRW가 기준입니다. 수수료, 슬리피지, Binance 증거금 5% 버퍼 및 Bithumb 주문 0.1% 버퍼를 차감하므로 실제 값은 이보다 조금 작습니다. 내부적으로는 이 현물 명목가치와 필요한 선물 증거금을 합친 자본 한도를 저장해 기존 주문 안전장치를 유지합니다. 실제 진입 시점에는 새로 조회한 잔고와 시세 배분을 기준으로 주문 예산을 필요할 때만 낮추며, 잔고가 늘어도 arm 시 확정한 최대 헤지 이상으로 자동 확대하지 않습니다.

## What the dashboard shows

- 진입·청산 호가 기준 김치 프리미엄
- Bithumb KRW/XRP 및 Binance 담보 잔고
- Binance XRP 숏, 레버리지, 청산가, 미실현 손익
- 현물 손익, 선물 손익, 프리미엄 손익, 환율 손익, 추정 수수료와 순손익
- 완료된 거래별 국내·해외 진입/청산가, 김프, 환율, 진입 환율 고정 수익과 별도 환율 손익
- 실제 투입자본 대비 거래 ROE를 복리 연결한 전체 수익률과 동일 자본·기간의 S&P 500 비교 차트. `performance.test_mode`에서는 누적 전략 손익을 설정한 테스트 초기 자본으로 나눈 ROE를 표시
- 현재 계좌의 Binance XRP/USDT 숏과 Bithumb XRP/KRW 현물 다리의 정합성
- 체결 응답에서 정확한 진입가를 얻지 못해 당시 시세를 사용한 경우의 `estimated` 표시

손익 분해는 다음 항등식으로 맞춰집니다.

```text
Gross P&L = Bithumb spot P&L + Binance short P&L
          = Kimchi-basis P&L + FX P&L
Net P&L   = Gross P&L - estimated round-trip fees
```

위 손익 분해는 거래 원인을 설명하는 모델값입니다. 라이브 거래의 확정 전략 수익은 `Bithumb 평가액 변화 + Binance USDT 잔고 변화 × 진입 USD/KRW`로 기록합니다. 종료 환율로 재평가한 해외 잔고의 환율 손익과 현재 환율 기준 총자산 변화는 별도 필드로 보존합니다. 거래별 ROE는 고정환율 전략 수익을 `Bithumb 현물 투입금 + Binance 초기 증거금의 진입 환율 환산액`으로 나누며, 전체 ROE는 각 거래의 ROE를 복리 연결합니다.

김프 계산은 아래 식만 사용합니다.

```text
KIMP (%) = (Bithumb XRP/KRW ÷ (Binance XRP/USDT × actual USD/KRW) - 1) × 100
```

USD/KRW는 Yahoo Finance의 `KRW=X` 외환 시장 시세가 1차 소스입니다. 장애 시 [ExchangeRate-API](https://www.exchangerate-api.com)의 일일 USD/KRW를 fallback으로 사용합니다. Bithumb `USDT/KRW`는 이 식에 들어가지 않습니다.

## Install

Python 3.11 이상이 필요합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
```

`.env`에 API 키를 입력합니다. Bithumb API 2.0/2.1 키는 `BITHUMB_API_VERSION=2.0`(기본값)으로 JWT 인증을 사용합니다. 구형 API 1.0 키를 유지할 때만 `BITHUMB_API_VERSION=1.0`으로 바꾸세요. 읽기 전용 모니터링에는 잔고·포지션 읽기 권한만 있으면 됩니다. 라이브 테스트를 의도적으로 켤 때만 Bithumb 주문과 Binance Futures 주문 권한을 추가하고, 출금 권한은 켜지 마세요.

텔레그램 알림을 사용하려면 `.env`의 `TELEGRAM_BOT_TOKEN`과 `TELEGRAM_CHAT_ID`를 모두 설정하세요. 한쪽만 설정하면 오구성을 숨기지 않도록 앱 시작이 거부됩니다. 봇은 메시지를 수신하거나 명령을 실행하지 않고 알림만 발신합니다.

## Telegram notifications

- 양 거래소 hedge 체결 및 청산 상세(체결가, 김프, 수량, 실제 잔고 손익·ROE, 예상 손익·수수료)
- Binance 숏의 청산가 거리, 계좌 증거금률, 유지증거금, 포지션 ROE 위험 경고 및 강제청산 결과
- 자동매매 ON/OFF 및 안전 조건에 따른 강제 중지
- 자동매매 중 1시간 간격 시세·김프·포지션·평가손익·잔고 요약
- 시장 데이터, 계좌, 포지션 동기화, 주문 실행 오류 상세
- 서비스 시작/종료, 라이브 세션 무장/해제, 외부 포지션 감지

동일한 오류가 짧은 주기로 반복될 때는 최초 한 번만 전송하며, 오류가 해소된 뒤 다시 발생하면 새로 알립니다. 텔레그램 전송 장애는 대시보드의 `telegram` 오류로 남지만 거래 실행 결과를 바꾸지는 않습니다.

## Run

대시보드는 로컬 인터페이스에만 바인딩됩니다.

```bash
source .venv/bin/activate
kimp-dashboard
```

브라우저에서 [http://127.0.0.1:8765](http://127.0.0.1:8765)를 엽니다.

읽기 전용 JSON 스냅샷만 확인하려면:

```bash
kimp-bot --once
```

## Configuration

기본값은 `config/settings.yaml`에 있습니다. `trading.order_amount_krw`는 XRP 수량을 계산할 때 사용할 자본 예산이고, `risk.max_experiment_krw`는 현물 현금과 선물 증거금 합계의 절대 상한입니다. 두 값은 설정 파일 또는 GUI에서 변경할 수 있습니다. GUI에서 바꾼 값은 검증 후 `config/settings.yaml`에 원자적으로 저장되어 서버를 재시작해도 유지됩니다. 최대 자본을 바꾸면 라이브 세션과 자동 거래가 해제됩니다. 비밀키는 서버 밖으로 전달되거나 설정 파일에 저장되지 않습니다. 포지션이 감지된 동안에는 자산 심볼을 변경할 수 없습니다.

테스트용 ROE는 `performance.test_mode: true`로 켭니다. 이 모드에서는 테스트 모드가 활성화된 상태에서 새로 청산한 거래만 집계하고, 그 누적 진입 환율 고정 전략 손익을 `performance.initial_capital_krw`로 나눕니다. 현재 설정은 20,000 KRW입니다. 기존 실거래는 테스트 성과에서 제외되며, 실제 투입자본과 계좌 평가잔고는 그대로 기록됩니다. 주문 크기나 주문 안전 한도도 이 설정으로 바뀌지 않습니다. 운영 방식의 거래별 투입자본 시간가중 ROE로 돌아가려면 `test_mode`만 `false`로 변경합니다.

실행 거래소 조합은 Bithumb 현물(`SYMBOL/KRW`)과 Binance USD-M 무기한 선물(`SYMBOL/USDT:USDT`)로 고정되어 있습니다. 이전 버전의 `risk.require_session_arm`과 `exchanges.*.market_type` 설정은 더 이상 지원되지 않으며, 다음 GUI 설정 저장 때 파일에서 제거됩니다.

Binance 청산 위험은 `trading.poll_interval_seconds`마다 확인합니다. 기본 경고 기준은 청산가 거리 20% 이하, 계좌 증거금률 60% 이상, 숏 ROE -70% 이하이고, 강제청산 기준은 각각 5% 이하, 85% 이상, -85% 이하입니다. 세 지표 중 하나만 기준을 충족해도 해당 단계가 발동합니다. 유지증거금은 절대 금액만으로 위험을 판정하지 않고 `유지증거금 / 총 증거금 잔고`인 계좌 증거금률 계산에 반영합니다. 강제청산 구간에서는 자동매매와 라이브 세션을 즉시 해제한 뒤 Binance reduce-only 시장가 청산과 같은 수량의 Bithumb 시장가 매도를 수행합니다. 실제 강제청산은 `KIMP_LIVE_TRADING=true`인 라이브 모드에서 앱이 생성한 managed hedge에만 실행하며, 글로벌 라이브 주문 차단 상태나 외부 포지션에서는 동일한 지표로 긴급 경고만 보냅니다. 임계값은 `risk.liquidation_*`, `risk.margin_ratio_*`, `risk.short_roe_*` 항목에서 변경할 수 있습니다.

`USD/KRW`는 김프 및 환율 손익 계산에 사용되는 실제 외환 시세이고, `USDT/KRW`는 국내 스테이블코인 시장의 괴리 관찰용입니다. Binance 포지션 조회·검증·청산은 `XRP/USDT:USDT` 시장으로 고정되며, 다른 담보 시장의 포지션은 managed hedge로 인정하지 않습니다.

관리 포지션이 전량 또는 부분 청산될 때마다 거래 내역은 `data/trading_logs.json`에 원자적으로 저장됩니다. 새 라이브 거래는 진입 직전과 청산 직후의 국내·해외 계좌 평가잔고, 진입 환율 고정 전략 수익, 환율 손익, 총자산 변화와 ROE 계산 기준을 함께 보존합니다. 운영 방식의 **Performance** 메뉴는 투입자본 대비 거래 ROE를 복리 연결하고, 테스트 모드에서는 누적 전략 손익을 고정 초기 자본으로 나눕니다. 각 방식과 같은 자본을 같은 기간 동안 S&P 500에 투자한 결과도 비교합니다. 비교 데이터는 [Yahoo Finance S&P 500](https://finance.yahoo.com/quote/%5EGSPC/)의 최근 2년 시간봉 종가를 사용하며 전략과 동일하게 환율 변동을 제외합니다. 요청 범위는 거래 시각과 무관하게 고정되어 있으며, 배당과 거래비용은 포함하지 않습니다. 잔고 스냅샷이 없는 기존 로그, 이전 종료환율 평가 방식의 로그와 시뮬레이션 로그는 새 전략 수익률에서 제외됩니다. 로그에는 API 키나 계정 인증 정보가 포함되지 않습니다.

## Test

테스트는 가짜 거래소 객체만 사용하며 실제 주문을 보내지 않습니다. 프런트엔드 단위 테스트에는 Node.js 20 이상이 필요합니다.

```bash
python -m pytest -q
ruff check src tests
ruff format --check src tests
node --test tests/*.test.mjs
```

라이브 전에는 반드시 GUI에서 두 계좌가 모두 `Authenticated`, 포지션이 `Verified`, 오류 패널이 비어 있는지 확인하세요. 한 다리라도 인증 또는 동기화에 실패하면 라이브 주문을 진행하지 마세요.
