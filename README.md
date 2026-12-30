# Refind DATA

다시찾음은 **대한민국 전국**을 수색 범위로 삼습니다. 이 저장소에서는 경찰청 공공데이터 API를 통해 경찰관서와 포털기관의 공개 습득물을 수집하고 AI와 백엔드가 사용할 수 있는 공통 형식으로 정규화합니다.

기획과 수색 범위는 [다시찾음 팀 Notion](https://app.notion.com/p/3bb08703035580f88aabcb7c06b0535b)에서 관리합니다.

## 수집 범위와 구현 현황

| 용도 | 출처 | 조회 범위 |
|---|---|---|
| [수색카드 매칭용 수집기](collectors/police_items.py) | 경찰관서 | 전국의 지정 기간 전체 페이지를 조회합니다. 기본값은 한국 날짜로 오늘까지 30일입니다. |
| [일일 수집기](collectors/daily_police_items.py) | 경찰관서, 선택 시 포털기관 포함 | 한국 날짜로 어제까지 30일을 재조회합니다. 마지막 수집 이후 빠진 기간도 포함합니다. |
| [보관 종료 확인](collectors/police_custody.py) | 경찰관서·포털기관 상세 조회 | BE가 선별한 활성 후보의 보관 상태를 확인합니다. 기본 상한은 하루 30회입니다. |
| [선택 사진 수집기](collectors/police_photos.py) | 기존 경찰관서·포털기관 목록 | BE가 선별한 습득물 사진을 검증해 별도 목록과 로컬 JPEG로 저장합니다. 기본 요청 상한은 자동 모드에서 하루 30건, 단발 실행에서 한 번에 30건입니다. |
| [포털기관 수집기](collectors/portal_institution.py) | 포털기관 | 지역코드나 보관기관 제한 없이 기간과 페이지를 지정합니다. 기본값은 1페이지, 최대 20건입니다. |
| [초기 실험 표본 생성기](scripts/build_seongnam_sample.py) | 경찰관서·포털기관 | 경기도 자료에서 성남 소재 보관기관을 선별해 사진 30건과 텍스트 30건을 구성합니다. |

일일 수집기는 직접 실행해 둔 동안만 작동합니다. 두 출처를 함께 받으려면 `--include-portal`을 지정합니다. 포털기관의 표본 수집기는 별도로 실행합니다. **지역 제한 없이 일부 페이지를 조회한 결과를 전국 전체 건수로 해석하지 않습니다.**

분실 지역과 보관기관의 소재지가 다르거나 보관기관 정보가 비어 있어도 후보로 남깁니다. 실제 습득 위치를 확인할 수 있을 때 위치 유사도에 반영합니다.

## 담당 범위

```text
공공데이터 API 호출
→ XML 파싱
→ 날짜·출처·식별자 정규화
→ 기본 이미지와 실제 사진 URL 구분
→ 중복 제거
→ CSV·JSON 저장
```

목록 수집기는 사진 파일을 직접 내려받지 않고 `image_url`과 `has_real_image`를 저장합니다. 경찰관서 수집기와 일일 수집기는 두 출처의 물품명과 제목에서 휴대전화 번호와 6자리 이상 연속 숫자를 가립니다. 별도 포털기관 표본 수집기에는 이 처리가 없습니다. 다른 개인정보가 남을 수 있으므로 결과물은 비공개로 관리합니다.

## 저장소 구조

```text
DATA/
├─ collectors/                 # 공공데이터 수집 및 정규화
│  ├─ police_items.py          # 전국 경찰관서 목록과 BE 연동용 JSON
│  ├─ daily_police_items.py    # 경찰관서·포털기관 일일 수집과 중단 기간 복구
│  ├─ police_custody.py        # 상세 조회로 확인한 보관 종료 식별자 누적
│  ├─ candidate_keys.py        # 후보 식별자 검증과 일일 요청 기록
│  ├─ police_photos.py         # 별도 목록과 비교용 사진 저장
│  ├─ police_api.py            # API 주소, 요청 URL, 숫자 마스킹
│  └─ portal_institution.py
├─ scripts/                    # 팀원이 실행할 보조 스크립트
│  ├─ build_seongnam_sample.py # 두 API에서 성남 30+30 표본 생성
│  └─ run_portal_sample.ps1
├─ tests/                      # 파서와 정규화 테스트
├─ data/                       # 생성 데이터(README 외 Git 제외)
├─ images/                     # 다운로드 이미지(README 외 Git 제외)
├─ .env.example
├─ .gitignore
├─ requirements-photos.txt    # 사진 수집용 Pillow
└─ requirements.txt
```

## 처음 실행하기

Python 3.11 이상을 권장합니다. 목록 수집기는 Python 표준 라이브러리만 사용합니다.

1. `.env.example`을 복사하여 `.env`를 만듭니다.
2. 공공데이터포털에서 발급받은 일반 인증키를 입력합니다.

```text
DATA_GO_KR_PORTAL_KEY=발급받은_인증키
```

`.env`는 절대 GitHub·노션·메신저에 올리지 않습니다.

### 경찰관서 목록을 가져와 BE에 연결하기

경찰청의 경찰관서 습득물 조회 서비스 이용 승인이 필요합니다. `DATA` 폴더에서 실행하면
`getLosfundInfoAccToClAreaPd`를 지역 제한 없이 페이지당 100건씩 조회합니다.

```bash
python -m collectors.police_items
```

기간을 정하려면 `--start 20260801 --end 20260807`처럼 입력합니다. 종료일만 지정하면
종료일을 포함해 30일을 조회합니다. 호출 한도에 맞게 `--rows`와 조회 기간을 조절하세요.

- 전체 페이지가 확인되면 `data/processed/police_items.json`을 UTF-8 JSON 배열로 교체합니다. 관리번호와 정수 순번이 같은 행은 마지막 유효한 값만 남깁니다.
- 관리번호·순번·물품명이 유효하지 않거나 날짜가 잘못된 행은 제외하고 건수를 표시합니다. 습득일이 누락된 경우에는 빈 문자열을 사용합니다. 선택 항목이 길이 제한을 넘으면 해당 값을 비웁니다.
- 전체 조회 기간에 오늘이 포함되면 어제까지와 오늘을 나눠 조회합니다. 오늘의 전체 건수가 수집 중 바뀌면 해당 구간만 한 번 더 시도합니다. 계속 바뀌면 `--end`를 어제로 지정해 과거 자료부터 받으세요.
- 통신 오류와 일시적인 서버 오류는 20초 제한으로 최대 3번 시도합니다. XML 오류, API 오류, 건수 불일치, 가득 찬 페이지 반복, 저장 실패가 발생하면 기존 파일을 유지합니다.
- `--pages 1`처럼 범위를 제한해 일부 페이지만 받으면 `police_items_sample.json`에 따로 저장합니다. 표본을 전체 수집 파일로 사용하지 마세요.

전체 수집이 끝나면 같은 상위 폴더의 `BE`로 이동해 로컬 DB와 AI 서버 설정을 확인하고 실행합니다.

```bash
cd ../BE
./gradlew bootRun --args='--spring.profiles.active=local --refind.police-items-file=../DATA/data/processed/police_items.json'
```

위 명령은 BE가 시작할 때 지정한 파일을 한 번 읽습니다. 실제 인증키와 생성된 JSON은 커밋하지 않습니다.

### 경찰관서와 포털기관 자료를 매일 갱신하기

`DATA` 폴더에서 실행합니다. 기본 명령은 경찰관서만 수집합니다. 처음에는 즉시 수집하고 이후에는 한국 시각 자정에 갱신합니다. Ctrl+C로 취소하면 종료 코드 130을 반환하고 다음 날 다시 실행되지 않습니다. 운영체제에 예약 작업을 설치하지 않습니다.

```bash
python3 -m collectors.daily_police_items
```

**포털기관도 포함하려면** 같은 인증키로 경찰관서와 포털기관 두 조회 서비스 모두 이용할 수 있어야 합니다. 아래 명령은 두 출처를 한 번 확인하고 종료합니다. 계속 실행하려면 `--once`를 빼세요.

```bash
python3 -m collectors.daily_police_items --include-portal --once
```

- 두 API 모두 지역과 보관기관을 제한하지 않고 지정 기간의 전체 페이지를 받습니다. 포털기관도 `getPtLosfundInfoAccToClAreaPd`로 조회할 때 경찰관서와 같은 건수·페이지 검증, 날짜·순번 정규화, 마스킹을 적용합니다. 한 출처가 실패하면 부분 결과를 공개하지 않고 기존 목록과 성공 기록을 유지합니다.
- 두 출처를 합쳐 기존 `police_items.json` 한 파일로 저장합니다. `source`는 `POLICE`와 `PORTAL_INSTITUTION`을 구분합니다. 같은 관리번호와 정수 순번도 출처가 다르면 두 건으로 남기고, 같은 출처 내에서는 마지막 유효한 행을 사용합니다.
- 수집 범위를 전환하면 같은 날이라도 재조회합니다. 경찰관서만 선택하면 새 파일에는 경찰관서 목록만 담깁니다. 이때도 이전 포털기관 성공일을 보존합니다. 나중에 통합 수집으로 돌아오면 그 사이 빠진 날짜를 두 출처의 조회 기간에 포함합니다. 포털기관을 처음 켤 때는 현재 조회 기간부터 시작합니다. 기존 성공 기록에 출처 정보가 없으면 경찰관서 전용으로 처리합니다.

**공통 실행 방식**

- 기본 조회 기간은 **어제까지 30일**입니다. 당일 자료는 다음 날 반영합니다. `--days 3`처럼 기간을 줄이면 호출량이 줄지만 뒤늦은 등록이나 수정도 놓칠 수 있습니다. 페이지당 기본 100건이며 `--rows`로 조절합니다.
- 마지막 성공 이후 빠진 날이 있으면 조회 시작일을 앞당깁니다. 중단 기간이 길어지면 API 호출 한도와 메모리 사용량을 확인하세요. 이미 같은 기간을 수집했고 파일 내용도 같으면 다시 요청하지 않습니다.
- 한 번만 확인하고 종료하려면 `python3 -m collectors.daily_police_items --once`를 사용합니다. `--output-dir`로 출력 폴더를 분리할 수 있습니다. 같은 폴더에서는 일일 수집기 하나만 실행할 수 있습니다. 기존 단발 수집기를 함께 쓰려면 별도 폴더를 지정하세요.
- 전체 페이지를 확인한 뒤 `data/processed/police_items.json`을 한 번에 교체하고, 조회 기간·완료 시각·파일 확인값·포털기관 포함 여부(`include_portal`)·마지막 포털기관 수집 종료일(`portal_end`)을 `police_items.last-success.json`에 기록합니다. 파일이 사라지거나 내용이 달라지면 이전 조회 기간도 다시 가져옵니다. 이는 DATA의 수집 기록이며 BE의 저장 여부는 BE 로그에서 확인합니다.
- BE가 장기간 중지돼 이전 파일을 반영하지 못했고 해당 기간이 최신 목록에서 빠졌다면, 누락 기간을 포함하도록 `--days`를 늘려 `--output-dir`로 지정한 별도 폴더에 수집한 뒤 BE에 반영하세요. 포털기관도 필요하면 `--include-portal`을 함께 사용하세요.
- 일시적인 통신·서버 오류는 요청당 최대 3회 시도합니다. 계속 실행하는 모드에서 수집에 실패하면 15분 뒤 한 번 더 시도하고 다시 실패하면 종료합니다. `--once`는 15분 대기 없이 실패를 반환합니다. 수집 실패 시 마지막 성공 기록은 유지됩니다. 로컬 설정·기록 오류나 쓰기 권한 문제는 원인을 수정한 후 다시 실행하세요.

다른 터미널에서 `BE` 폴더로 이동해 로컬 DB와 AI 서버를 준비하고 다음 명령으로 실행합니다. BE는 첫 파일을 기다릴 수 있으며 이후 1분 간격으로 파일 교체를 확인합니다. 재시작 없이 새 자료와 변경된 자료를 활성 수색카드와 비교합니다.

```bash
./gradlew bootRun --args='--spring.profiles.active=local --refind.police-items-file=../DATA/data/processed/police_items.json --refind.watch-police-items'
```

### 수색 중인 카드의 후보 보관 상태 확인하기

선택 기능입니다. 목록에서 빠진 항목도 조회할 수 있도록 BE가 활성 후보의 출처·관리번호·순번을 사진 선별과 별도로 전달합니다. 사진이 없는 후보도 포함됩니다. 로컬 DB와 AI 서버를 준비한 뒤 **BE**에서 아래 명령으로 실행합니다.

```bash
AI_ANALYSIS_BASE_URL=http://127.0.0.1:8001 ./gradlew bootRun \
  --args='--spring.profiles.active=local --refind.police-items-file=../DATA/data/processed/police_items.json --refind.watch-police-items --refind.custody-selection-file=../DATA/data/custody/selected.json --refind.custody-ended-file=../DATA/data/custody/ended.json'
```

**DATA**에서 기존 `DATA_GO_KR_PORTAL_KEY`를 사용합니다. 출처별 상세 조회 권한이 필요합니다. 키 없이 파일 연결만 검증할 때는 `--max-requests 0`으로 실행합니다.

```bash
python3 -m collectors.police_custody --selection data/custody/selected.json \
  --output data/custody/ended.json --max-requests 30 --watch
```

- `--watch`를 지정하면 1분마다 확인하고 생략하면 한 번 실행합니다. 3분 이내에 갱신된 선별 배열만 처리합니다. 파일이 바뀌거나 오래되면 다음 요청을 보류합니다. 감시 중 선별 JSON이 손상되면 요청을 건너뛰고 다음 확인 때 새 파일을 읽습니다. 선별 파일과 종료 파일은 반드시 다른 경로에 둡니다.
- [경찰관서 상세 조회](https://www.data.go.kr/data/15058696/openapi.do)와 [포털기관 상세 조회](https://www.data.go.kr/data/15057670/openapi.do)에 `ATC_ID`, `FD_SN`을 보냅니다. 성공 응답의 단일 항목에서 관리번호와 순번이 일치해야 합니다. `totalCount`가 있으면 1인지 확인합니다. 중복·상충하는 응답, 목록 누락, 보관기관 변경, 이관·인계, 예정 상태, 알 수 없는 값, 응답 오류로는 종료 처리하지 않습니다.
- `csteSteNm`의 공백을 제거한 값이 **반환, 반환완료, 반환종결, 본인인도, 본인인도완료, 폐기, 폐기완료, 국고귀속, 국고귀속완료, 양여, 양여완료, 보관종료** 중 하나와 일치할 때만 종료로 분류합니다. 이 목록은 프로젝트의 보수적 판정 기준입니다. 두 출처의 실제 응답과 상태 표기는 인증키 확보 후 추가 검증해야 합니다.
- 하루 한도는 한국 날짜 기준으로 출력 폴더별로 적용합니다. 실패·중단도 포함하며 단발 실행과 감시 실행이 같은 `custody-attempts.json`을 공유합니다. 같은 항목은 하루에 한 번만 요청합니다. 사진 요청 한도는 별도입니다.
- 새 후보와 이전에 확인한 후보를 번갈아 조회합니다. 재확인 순서는 마지막 조회일이 가장 오래된 항목부터입니다. 한쪽에 후보가 없으면 나머지에 한도를 사용합니다. 하루 한도가 1회이면 날짜에 따라 먼저 조회할 그룹을 바꿉니다. 선별 목록에 계속 남은 후보는 30일이 지나도 재확인 순서를 유지합니다.
- `ended.json`은 아래 형식으로 확인된 종료 식별자만 누적합니다. 각 확인 직후 파일 전체를 교체합니다. 관리번호가 같아도 출처나 순번이 다르면 별개입니다. 전체 응답은 저장하지 않습니다. 종료 기록과 요청 기록은 비공개로 보존하세요.

```json
{"custody_ended": [{"source": "POLICE", "atc_id": "EXAMPLE", "found_sequence": "1"}]}
```

사진 자동 수집을 함께 쓰려면 아래 사진용 BE 명령에 위의 `--refind.custody-selection-file`과 `--refind.custody-ended-file`을 추가해 BE를 하나만 실행합니다. DATA 사진 명령에는 `--custody-ended data/custody/ended.json`을 추가합니다.

### 수색 중인 카드와 관련된 사진 자동 수집하기

일일 수집기와 별도 터미널에서 실행합니다. 기존 `data/processed/police_items.json`이 있으면 목록 인증키 없이도 동작합니다. 실제 사진 서버 요청은 발생하므로 파일 연결만 확인하려면 `--max-downloads 0`을 지정하세요.

**1. DATA**에서 실행합니다.

```bash
python3 -m pip install -r requirements-photos.txt
python3 -m collectors.police_photos --watch --selection data/selected.json --max-downloads 30
```

**2. BE**에서 로컬 DB와 AI 서버를 준비한 후 실행합니다. 아래 명령은 두 저장소가 같은 상위 폴더에 있을 때 사용합니다.

```bash
AI_ANALYSIS_BASE_URL=http://127.0.0.1:8001 ./gradlew bootRun \
  --args='--spring.profiles.active=local --refind.police-items-file=../DATA/data/with_photos/police_items.json --app.matching.photo-directory=../DATA/data/with_photos/images --refind.photo-selection-file=../DATA/data/selected.json --refind.watch-police-items'
```

1. DATA는 시작·재시작 시와 원본 변경 직후에 전체 목록과 재사용할 수 있는 검증 사진을 먼저 `data/with_photos/police_items.json`에 동기화합니다. 이때는 새 사진을 요청하지 않습니다. 원본이 아직 없으면 기다립니다.
2. 자동 모드의 BE 입력에서는 허용한 주소의 사진만 `has_real_image`가 참입니다. 원본은 유지합니다. BE는 재매칭을 마치면 수색 중인 카드별로 사진이 있는 상위 후보 5개를 골라 `data/selected.json`을 갱신합니다. 선별 파일에는 출처, 관리번호, 순번만 담습니다.
3. DATA는 1분 간격으로 원본과 선별 파일을 확인합니다. 선별된 사진을 검증하고 연결 정보가 달라졌을 때만 BE 입력을 교체합니다. BE는 변경된 습득물을 다시 비교합니다. 종료하려면 Ctrl+C를 누르세요.

**자동 모드의 요청 제한**

- `--selection`이 필수입니다. 원본과 BE 입력을 동기화한 후 3분 이내에 갱신된 유효한 선별 파일만 사용합니다. 선별 파일의 수정 시각이 원본과 BE 입력보다 최신이어야 합니다. 선별 파일이 없거나 비어 있어도 전체 목록과 검증된 기존 사진은 유지합니다. 수집 도중 원본 또는 선별 파일이 바뀌면 다음 확인까지 새 요청을 멈춥니다.
- `--max-downloads`는 **출력 폴더별 한국 날짜 하루 상한**입니다. 실패와 중단을 포함해 요청 직전에 URL 해시와 날짜를 `data/with_photos/photo-attempts.json`에 기록합니다. 재시작해도 상한을 유지하려면 이 파일을 보존하세요. 단발 실행에는 자동 모드의 일일 한도가 적용되지 않습니다.
- 같은 주소는 하루에 한 번만 시도합니다. 다음 날 미처리 항목을 이어서 확인합니다. 최근 30일간 시도하지 않은 주소부터, 다음으로 시도한 지 오래된 주소부터 처리합니다. 조건이 같으면 BE가 보낸 순서를 따릅니다. 자동 모드에서는 `--refresh`를 사용할 수 없습니다.

### 기존 목록에 비교용 사진 한 번 연결하기

목록 수집을 마친 뒤 필요할 때 별도로 실행합니다. 기존 `police_items.json`만 있으면 목록 API를 다시 호출하거나 인증키를 읽지 않습니다. 아래 예시는 사진 서버에 최대 30번 요청합니다.

```bash
python3 -m pip install -r requirements-photos.txt
python3 -m collectors.police_photos --input data/processed/police_items.json --output data/with_photos/police_items.json --max-downloads 30
```

| 옵션 | 동작 |
| --- | --- |
| `--selection data/selected.json` | 선택 파일에 있는 항목만 새로 요청합니다. 생략하면 입력 목록 순서로 처리합니다. 선택하지 않은 행도 결과에 남습니다. |
| `--max-downloads 0` | 사진 서버에 요청하지 않고 이전 출력과 검증된 JPEG만 재사용합니다. 양수인 경우 실패한 요청도 상한에 포함합니다. |
| `--refresh` | 주소가 바뀌지 않은 사진도 상한 내에서 다시 요청합니다. 재요청 실패 시 같은 주소의 검증된 JPEG를 유지합니다. |

단발 실행에서 수집 대상을 제한하려면 `--selection`으로 다음 형식의 파일을 지정합니다. 자동 실행에서는 BE가 이 파일을 관리합니다. 출처·관리번호·순번은 문자열이며 사용자 정보와 사진 주소를 넣지 않습니다.

```json
[
  {"source": "POLICE", "atc_id": "EXAMPLE", "found_sequence": "1"},
  {"source": "PORTAL_INSTITUTION", "atc_id": "EXAMPLE", "found_sequence": "1"}
]
```

**두 실행 방식의 공통 규칙**

- 선택 옵션 `--custody-ended data/custody/ended.json`을 지정하면 보관 종료가 확인된 물건의 사진을 새로 요청하지 않습니다. 파일이 없거나 유효하지 않을 때는 전체 목록과 기존 사진만 동기화하고 새 요청을 보류합니다. 파일이 바뀌면 다음 요청 전에 멈춥니다.
- 입력에는 일일 수집기 또는 전체 목록 수집기의 JSON을 사용합니다. 원본, 선별 파일, 결과 파일은 서로 다른 경로를 지정하세요. 일일 수집기의 성공 기록과 기본 출력은 변경하지 않습니다.
- `has_real_image`가 참이고 허용한 HTTPS 호스트(`minwon24.police.go.kr`, `www.lost112.go.kr`)에 있는 정적 JPG·PNG·WebP 경로만 검토합니다. 리다이렉트, 쿼리, 기본 이미지, 동영상·애니메이션, 5 MiB 초과 또는 1,200만 픽셀 초과 이미지는 받지 않습니다. 실제 응답 주소와 사진 제공 범위는 실데이터로 추가 확인해야 합니다.
- 사진 방향을 보정하고 메타데이터를 버린 뒤 긴 변 768픽셀, 최대 256 KiB의 JPEG로 저장합니다. 사진의 얼굴과 번호가 자동으로 가려지지는 않습니다. 이미지·결과 파일은 로컬에서 비공개로 관리하고 검수 없이 저장소나 외부 모델에 전송하지 않습니다.
- 같은 주소는 한 번만 요청합니다. 파일 이름은 정규화한 JPEG의 SHA-256을 사용합니다. 다음 실행은 이전 결과 파일에서 같은 주소를 찾고 JPEG의 해시를 검증해 재사용합니다. 한도 밖이거나 요청에 실패해도 같은 주소의 검증된 파일이 있으면 연결을 유지합니다. 검증된 사진이 없거나 기본 이미지로 바뀌면 해당 행은 글로 비교할 수 있습니다.
- 사진 저장이 끝나야 새 JSON이 기존 결과를 교체합니다. 디스크 오류나 잘못된 목록으로 중단되면 기존 JSON을 유지합니다. 이전 JPEG는 BE가 계속 참조할 수 있어 자동 삭제하지 않습니다.

단발 실행 결과만 확인할 때는 **사진 단계의 결과**와 그 파일 옆의 `images` 폴더를 함께 지정합니다. 아래 예시는 같은 상위 폴더의 `BE`에서 실행합니다.

```bash
./gradlew bootRun --args='--spring.profiles.active=local --refind.police-items-file=../DATA/data/with_photos/police_items.json --app.matching.photo-directory=../DATA/data/with_photos/images --refind.watch-police-items'
```

### 포털기관 표본을 PowerShell에서 수집하기

```powershell
.\scripts\run_portal_sample.ps1
```

### 포털기관 표본을 Python으로 수집하기

```powershell
python -m collectors.portal_institution --rows 20 --pages 1
```

기간과 저장량을 지정할 수도 있습니다.

```powershell
python -m collectors.portal_institution `
  --start 20260801 `
  --end 20260825 `
  --rows 100 `
  --pages 5
```

결과는 기본적으로 `data/processed/`에 저장됩니다.

## 초기 실험 기록 · 성남 30+30 표본

2026-07-28~2026-08-26 경기도(`LCI000`) 자료에서 보관기관명(`depPlace`)을 기준으로 성남 소재 기관을 선별했습니다. 이 조건은 표본 재현에만 적용합니다. 해당 표본으로 실제 습득 지역 분포나 전국 수집률을 추정할 수 없습니다.

- 실제 이미지 포함 30건
- 사진 없이 텍스트로 검색할 항목 30건
- 두 출처를 합치되 `source`는 보존
- 이미지 표본에서 카드·신분증·현금·유가증권·지갑 등 고위험 범주 제외
- 장문 숫자와 전화번호 형태 텍스트 마스킹

생성 명령:

```powershell
python .\scripts\build_seongnam_sample.py
```

로컬 결과는 `data/samples/seongnam_30_30_v1/`에 생성됩니다. 주요 전달 파일은 다음과 같습니다.

| 파일 | 용도 |
|---|---|
| `all_items_60.jsonl` | AI·백엔드가 사용하는 기준 입력 |
| `with_image_30.csv` | 이미지 표본을 사람이 검토하는 목록 |
| `text_only_30.csv` | 텍스트 표본을 사람이 검토하는 목록 |
| `images/` | CSV의 `image_file` 상대경로가 가리키는 이미지 |
| `README.md` | 기간·범위·주의사항 |
| `checksums.sha256` | 파일 무결성 확인 |

생성된 사진은 `pii_review_status=NEEDS_MANUAL_REVIEW` 상태입니다. 30장을 직접 열어 카드번호·이름·전화번호·휴대전화 화면 등을 확인하기 전에는 GitHub, Notion 또는 공개 링크에 올리지 않습니다.

### 팀 전달 방식

- GitHub: 수집·정제 코드, 스키마, README, `.env.example`
- 비공개 OneDrive/Google Drive: 검수 완료한 `JSONL + CSV + images/ + README + checksums`
- 금지: `.env`, 인증키, 미검수 사진, 대용량 원본 ZIP의 Git 커밋

TXT 하나로 전달하지 않습니다. JSONL은 프로그램 입력, CSV는 사람 검토, 이미지 파일은 `image_file` 상대경로로 연결합니다. 현재 60건은 파이프라인 연결 시험용이며 가중치 평가는 별도의 `queries.jsonl`, `ground_truth.csv`, `pairs.csv`가 필요합니다.

## 테스트

```powershell
python -m unittest discover -s tests -v
```

테스트는 실제 API와 인증키를 사용하지 않습니다. `requirements-photos.txt`를 설치하면 모의 응답으로 사진 변환과 재사용도 검증합니다. Pillow가 없으면 이미지 처리 테스트만 건너뜁니다.

## 공통 출력 스키마

| 필드 | 설명 |
|---|---|
| `source` | 경찰관서 `POLICE` 또는 포털기관 `PORTAL_INSTITUTION` |
| `source_id` | 출처 내부에서 유일한 관리번호와 순번 조합 |
| `atc_id` | 경찰민원24 관리번호 |
| `found_sequence` | 습득물 순번 |
| `category` | 물품 분류 |
| `color` | 등록 색상 |
| `item_name` | 물품명 |
| `title` | 등록 제목 |
| `image_url` | 원본 사진 또는 기본 이미지 URL |
| `has_real_image` | 기본 이미지가 아닌 실제 사진으로 추정되는지 여부 |
| `storage_place` | 현재 보관기관 |
| `found_date` | `YYYY-MM-DD`로 통일한 습득일 |

사진 단계의 별도 결과에만 `image_sha256`을 추가합니다. 소문자 16진수 64자리 값은 `images/{image_sha256}.jpg`에 연결합니다. 명시적 `null`은 이전 로컬 사진 연결을 해제합니다. 필드가 없는 기존 목록은 BE의 로컬 사진 연결을 유지합니다.

`storage_place`는 실제 습득 위치와 다를 수 있으므로 AI 위치 점수에 그대로 사용하면 안 됩니다. 상세 API에서 습득 장소를 추가 확보한 뒤 별도 필드로 관리해야 합니다.

## 협업 원칙

- 실제 인증키가 담긴 `.env`는 각 실행 환경에서만 관리합니다.
- 생성된 전체 데이터와 사진은 Git에 커밋하지 않습니다.
- AI 팀에는 정규화된 스키마와 소규모 비식별 샘플만 공유합니다.
- BE와 AI가 필드를 사용하기 시작한 뒤에는 기존 필드명을 임의로 바꾸지 않습니다.
- API별 차이는 수집 모듈 안에서 흡수하고 출력 형식은 동일하게 유지합니다.
- AI 결과는 동일 물건을 확정하지 않고 확인할 후보를 추천하는 용도로 사용합니다.
