# Refind DATA

다시찾음은 **대한민국 전국**을 수색 범위로 삼습니다. 이 저장소에서는 경찰청 공공데이터 API를 통해 경찰관서와 포털기관의 공개 습득물을 수집하고 AI와 백엔드가 사용할 수 있는 공통 형식으로 정규화합니다.

기획과 수색 범위는 [다시찾음 팀 Notion](https://app.notion.com/p/3bb08703035580f88aabcb7c06b0535b)에서 관리합니다.

## 수집 범위와 구현 현황

| 용도 | 출처 | 조회 범위 |
|---|---|---|
| [수색카드 매칭용 수집기](collectors/police_items.py) | 경찰관서 | 전국의 지정 기간 전체 페이지를 조회합니다. 기본값은 한국 날짜로 오늘까지 30일입니다. |
| [포털기관 수집기](collectors/portal_institution.py) | 포털기관 | 지역코드나 보관기관 제한 없이 기간과 페이지를 지정합니다. 기본값은 1페이지, 최대 20건입니다. |
| [초기 실험 표본 생성기](scripts/build_seongnam_sample.py) | 경찰관서·포털기관 | 경기도 자료에서 성남 소재 보관기관을 선별해 사진 30건과 텍스트 30건을 구성합니다. |

수집기는 직접 실행하는 방식입니다. 두 출처의 정기 수집, 누락 구간 복구와 신규 자료의 자동 재매칭은 후속 작업입니다. **지역 제한 없이 일부 페이지를 조회한 결과를 전국 전체 건수로 해석하지 않습니다.**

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

목록 수집기는 사진 파일을 직접 내려받지 않고 `image_url`과 `has_real_image`를 저장합니다. 경찰관서 수집기는 물품명과 제목에서 휴대전화 번호와 6자리 이상 연속 숫자를 가립니다. 다른 개인정보가 남을 수 있으므로 결과물은 비공개로 관리합니다.

## 저장소 구조

```text
DATA/
├─ collectors/                 # 공공데이터 수집 및 정규화
│  ├─ police_items.py          # 전국 경찰관서 목록과 BE 연동용 JSON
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
└─ requirements.txt
```

## 처음 실행하기

Python 3.11 이상을 권장합니다. 현재는 외부 Python 패키지가 필요하지 않습니다.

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

BE는 시작할 때 지정한 파일을 읽습니다. 다음 수집 결과를 반영할 때도 파일을 지정해 다시 실행합니다. 실제 인증키와 생성된 JSON은 커밋하지 않습니다.

### 포털기관 목록을 PowerShell에서 실행

```powershell
.\scripts\run_portal_sample.ps1
```

### 포털기관 목록을 Python으로 직접 실행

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

테스트는 실제 API와 인증키를 사용하지 않으므로 누구나 실행할 수 있습니다.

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

`storage_place`는 실제 습득 위치와 다를 수 있으므로 AI 위치 점수에 그대로 사용하면 안 됩니다. 상세 API에서 습득 장소를 추가 확보한 뒤 별도 필드로 관리해야 합니다.

## 협업 원칙

- 실제 인증키가 담긴 `.env`는 각 실행 환경에서만 관리합니다.
- 생성된 전체 데이터와 사진은 Git에 커밋하지 않습니다.
- AI 팀에는 정규화된 스키마와 소규모 비식별 샘플만 공유합니다.
- BE와 AI가 필드를 사용하기 시작한 뒤에는 기존 필드명을 임의로 바꾸지 않습니다.
- API별 차이는 수집 모듈 안에서 흡수하고 출력 형식은 동일하게 유지합니다.
- AI 결과는 동일 물건을 확정하지 않고 확인할 후보를 추천하는 용도로 사용합니다.
