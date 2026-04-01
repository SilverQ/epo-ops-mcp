# EPO OPS MCP Server

EPO Open Patent Services(OPS) v3.2 REST API를 **Claude MCP 도구**로 제공하는 서버입니다.  
Claude Desktop에서 자연어로 특허 검색·분석을 수행할 수 있습니다.

---

## 📁 파일 구성

```
epo-ops-mcp/
├── epo_ops_server.py          # MCP 서버 본체 (Python)
├── requirements.txt           # 의존 패키지 목록
├── claude_desktop_config.json # Claude Desktop 설정 예시
└── README.md                  # 이 파일
```

---

## ⚙️ 설치 방법

### 1단계: Python 환경 확인 (3.10 이상 필요)
```bash
python3 --version
```

### 2단계: 의존 패키지 설치
```bash
pip install -r requirements.txt
# 또는 가상환경 사용 시:
python3 -m venv .venv
source .venv/bin/activate   # macOS/Linux
.venv\Scripts\activate      # Windows
pip install -r requirements.txt
```

### 3단계: EPO OPS API 키 발급
1. [https://developers.epo.org](https://developers.epo.org) 에서 계정 등록 (승인 최대 1-2일 소요)
2. **My Apps** → **Add App** → OPS v3.2 선택
3. 생성된 **Consumer Key** 와 **Consumer Secret** 복사

### 4단계: Claude Desktop 설정 파일 수정

#### 설정 파일 위치
| OS | 경로 |
|----|------|
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

#### 설정 내용 (기존 파일에 mcpServers 항목 추가)
```json
{
  "mcpServers": {
    "epo-ops": {
      "command": "python3",
      "args": ["/절대경로/epo-ops-mcp/epo_ops_server.py"],
      "env": {
        "EPO_OPS_KEY": "발급받은_Consumer_Key",
        "EPO_OPS_SECRET": "발급받은_Consumer_Secret"
      }
    }
  }
}
```

> **주의**: `args`의 경로는 실제 파일 위치의 **절대 경로**로 입력하세요.  
> Windows 예시: `"C:\\Users\\사용자명\\epo-ops-mcp\\epo_ops_server.py"`

### 5단계: Claude Desktop 재시작
설정 파일 저장 후 Claude Desktop을 완전히 종료하고 재시작합니다.  
툴바의 🔌 아이콘에서 **epo-ops** 서버가 연결되면 성공입니다.

---

## 🛠 제공 도구

### `epo_search` — 특허 검색
CQL 검색식으로 EPO OPS published-data를 검색합니다.  
**총 결과 500건 초과 시 검색 한정 요구 메시지를 반환합니다.**

| 파라미터 | 필수 | 기본값 | 설명 |
|---------|------|--------|------|
| `cql` | ✅ | — | CQL 검색식 |
| `range_begin` | ❌ | 1 | 결과 시작 번호 |
| `range_end` | ❌ | 25 | 결과 종료 번호 (최대 100) |
| `constituents` | ❌ | `biblio` | `biblio` / `abstract` / `biblio,abstract` |

**CQL 예시**
```
pa=Samsung and cpc=/low H01L and pd>=2022
ta all "solid state battery" and pn=KR
(pa="SK Hynix" or pa=Samsung) and pd within "20230101 20241231"
```

---

### `epo_get_biblio` — 서지 정보 조회
공개번호로 제목·출원인·발명자·분류·우선권 등을 조회합니다.

| 파라미터 | 필수 | 기본값 | 설명 |
|---------|------|--------|------|
| `number` | ✅ | — | epodoc 형식 공개번호 |
| `include_abstract` | ❌ | false | 초록 포함 여부 |

---

### `epo_get_family` — 패밀리 조회
동일 발명의 각국 출원(특허 패밀리) 목록을 조회합니다.

| 파라미터 | 필수 | 기본값 | 설명 |
|---------|------|--------|------|
| `number` | ✅ | — | epodoc 형식 공개번호 |
| `include_biblio` | ❌ | false | 각 구성원 서지 정보 포함 여부 |

---

### `epo_get_legal` — 법적 상태 조회
특허의 등록·소멸·이전·심판 등 법적 이벤트를 조회합니다.

| 파라미터 | 필수 |
|---------|------|
| `number` | ✅ |

---

### `epo_number_convert` — 번호 형식 변환
원본 번호 → epodoc / docdb 형식으로 변환합니다.

| 파라미터 | 필수 | 기본값 |
|---------|------|--------|
| `number` | ✅ | — |
| `input_format` | ❌ | `original` |
| `output_format` | ❌ | `epodoc` |
| `reference_type` | ❌ | `publication` |

---

## 🔐 인증 방식

EPO OPS는 **OAuth 2.0 Client Credentials** 방식을 사용합니다.
- 토큰 유효시간: 약 **20분**
- 서버가 자동으로 만료 직전에 토큰을 갱신합니다 (재인증 불필요)
- 토큰은 인메모리에만 저장되며 디스크에 기록되지 않습니다

인증 흐름:
```
Consumer Key + Secret
        ↓ Base64 인코딩
POST /3.2/auth/accesstoken
        ↓ Bearer Token (유효 ~20분)
GET  /rest-services/... (Authorization: Bearer <token>)
```

---

## 🚨 500건 초과 처리

검색 결과가 500건을 초과할 경우 서버는 다음을 반환합니다:

```
⚠️  검색 결과 초과 경고
총 2,847건이 검색되었으나 본 시스템은 500건으로 제한합니다.

아래 방법으로 검색 범위를 한정해 주세요:
  1. 날짜 범위 추가/축소: pd within "20230101 20241231"
  2. CPC 분류코드 세분화: cpc=/low H01L21 (서브클래스 지정)
  3. 국가 한정: pn=KR, pn=EP
  4. 출원인 지정: pa="회사명"
  5. 키워드 추가: ti all "specific keyword"
```

---

## 💡 Claude에서 활용 예시

Claude Desktop에서 다음과 같이 요청하면 MCP 도구가 자동 호출됩니다:

```
삼성전자의 2022년 이후 OLED 특허를 검색해줘.
EPO에서 SK하이닉스의 HBM 관련 특허를 찾아서 패밀리도 확인해줘.
EP1000000 특허의 서지정보와 법적 상태를 알려줘.
한국 출원인의 고체전지 배터리 특허를 CQL로 검색해줘.
```

---

## ⚡ EPO OPS Fair Use 정책

- 무료 등록 사용자는 **주당 일정 쿼터** 이내 무료 사용
- 쿼터 초과 시 HTTP 403 반환 (다음 주 리셋)
- 대용량 데이터 필요 시 EPO에 유료 플랜 신청

자세한 내용: [https://www.epo.org/en/searching-for-patents/technical/espacenet/ops](https://www.epo.org/en/searching-for-patents/technical/espacenet/ops)

---

## 🔧 문제 해결

| 증상 | 원인 | 해결 |
|------|------|------|
| `EPO_OPS_KEY 미설정` | 환경변수 누락 | `claude_desktop_config.json`의 env 확인 |
| `인증 실패 (401)` | 잘못된 Key/Secret | developers.epo.org에서 재확인 |
| `CQL 문법 오류 (400)` | 잘못된 CQL | CQL 검색식 문법 확인 |
| `할당량 초과 (403)` | Fair Use 초과 | 다음 주까지 대기 또는 유료 플랜 신청 |
| `요청 시간 초과 (408)` | 너무 복잡한 CQL | 검색 범위 축소 |
| `MCP 서버 미연결` | 경로 오류 | args의 절대 경로 재확인 |
