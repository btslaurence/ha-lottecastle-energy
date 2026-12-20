# Lotte Castle Smart Home Energy

롯데캐슬 스마트홈 웹(`smarthome.lottecastle.co.kr`)에서 세대 전기 사용량을 읽어 Home Assistant 센서로 만드는 커스텀 통합입니다. 이번 달 누적 사용량 센서를 에너지 대시보드의 **전력망 사용량**으로 쓸 수 있습니다.

## 설치

1. 마켓플레이스(HACS) → 사용자 지정 저장소에 이 저장소를 **Integration**으로 추가하고 다운로드합니다.
2. Home Assistant를 재시작합니다.
3. 설정 → 기기 및 서비스 → 통합 추가 → **Lotte Castle Smart Home Energy**를 고르고, 스마트홈 앱 아이디·비밀번호·단지 코드를 입력합니다.

## 센서

| 엔티티 | 내용 |
|---|---|
| `sensor.lottecastle_electricity_month` | 이번 달 누적 전력 사용량(kWh). `state_class: total`, `last_reset` = 사이트가 알려 주는 달의 1일 00:00(KST). 최근 6개월 기록은 `history` 속성(기록 DB에는 저장하지 않음) |
| `sensor.lottecastle_electricity_month_average` | 단지 세대평균의 이번 달 누적 |
| `sensor.lottecastle_electricity_month_projection` | 지금까지의 속도로 본 이번 달 예상(경과 시간 기준, 첫날은 없음) |
| `sensor.lottecastle_electricity_last_month` | 지난달 사용량 |
| `sensor.lottecastle_rank` | 사이트가 주는 `Rank` 값(의미 미확인, 기본 비활성) |

## 동작

- 30분마다 조회합니다. 사이트 값은 0.1kWh 단위입니다.
- 로그인: 사이트 로그인 화면과 같은 방식으로 공개키 RSA(PKCS#1 v1.5) 암호화 → OAuth 인가 코드 → 접근 토큰(JWT, 약 1시간). 조회는 `Authorization: Bearer` 토큰만 씁니다.
- 토큰이 만료되기 5분 전에 먼저 비밀번호 없이(페이지 로드 + 쿠키) 갱신을 시도하고, 안 되면 비밀번호로 다시 로그인합니다. 비밀번호 로그인은 10분에 한 번을 넘지 않습니다.
- 사이트는 로그인을 여러 번 실패하면 계정을 잠급니다(`ErrorCode -99`). 그래서 로그인이 거부되면 자동으로 다시 시도하지 않고 **재인증**을 요청한 채 멈춥니다.
- 진단 정보에 비밀번호 로그인·쿠키 갱신 횟수가 나옵니다(아이디·비밀번호는 가림).

## 개발

```
pip install pytest-homeassistant-custom-component
pytest
```

`tests/test_api.py`는 로컬 가짜 사이트로 로그인·토큰 재사용·갱신·오류를, `tests/test_ha.py`는 설정 흐름·센서·재인증을 시험합니다.
