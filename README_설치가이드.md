# 우리약국(호치민) 배달K 실시간 MCP 서버 · 자체 AI 주문 웹 — 설치 가이드

이 폴더는 두 가지를 한 번에 제공합니다.

1. **클로드(Claude) 사용자 정의 커넥터(Custom Connector)**용 Remote MCP 서버 (`/mcp`) —
   클로드 폰 앱·웹에서 **우리약국(호치민)의 배달K 매장(shop 7537) 공개 정보를 실시간으로 물어볼 수 있게** 해 줍니다. (MCP = Model Context Protocol, Streamable HTTP 방식)
2. **자체 AI 주문 웹** — 고객용 AI 주문 상담 채팅(`/chat`)과 약사용 주문판(`/admin`).
   Claude API(`ANTHROPIC_API_KEY`)의 Tool Use로 배달K 실시간 가격·재고를 확인해 답하고, 고객이 장바구니로 주문하면 SQLite에 저장해 약사 주문판에서 상태를 바꾸면 고객 화면에 5초마다 실시간 반영됩니다.
   `/admin` 의 **[⚙️ AI 답변 설정]** 에서 사장님이 안내 지침·첫 인사 공지를 적어 저장하면 코드 수정·재배포 없이 `/chat` AI 답변에 바로 반영됩니다.

> **읽기 전용 원칙**은 그대로입니다. 서버는 배달K 공개 스토어프론트에 **GET 요청만** 보내며,
> 배달K 로그인·주문·결제·가격 수정·재고 변경은 절대 하지 않습니다.
> 고객 주문은 이 서버의 자체 주문함(SQLite `orders.db`)에만 쌓입니다.

---

## 0. 무엇을 물어볼 수 있나요? (도구 5개)

| 도구 | 하는 일 | 예시 질문 |
|---|---|---|
| `get_shop_info` | 지금 영업 중인지(open/closed), 영업시간(08:00~22:00), 배달 가능 시간, 공지, 최소주문금액(배달 주문 100,000동 이상 · 포장·방문예약 주문은 제한 없음), 배달비(호치민 전역 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · 빈홈 그랜드파크 80,000동 · 지정 무료구역 500,000동 미만 시 최대 100,000동)·배달 예상시간, 결제방법, 주소·전화번호 | "우리약국 지금 열었어?", "몇 시까지 해?", "배달비 있어?" |
| `search_menu(query)` | 상품명·태그로 메뉴 검색. 상품명, 가격(VND), 판매 상태(판매중/품절/판매중지), 재고, 카테고리, 옵션(추가금), 설명, 사진 URL | "타이레놀 얼마야?", "타이레놀 재고 있어?", "감기약 뭐 있어?" |
| `list_categories()` | 전체 카테고리 31개와 카테고리별 상품 수 | "카테고리 뭐 있어?" |
| `get_category_items(category_name)` | 카테고리 하나의 상품 전체를 실시간 가격·재고 상태와 함께 | "진통해열/소염제 전체 보여줘", "증상별 조제약 뭐 있어?" |
| `get_sold_out_items()` | 지금 품절(재고 0)이거나 판매중지된 상품 목록 | "품절된 약 뭐야?", "지금 못 파는 약 알려줘" |

- 데이터는 배달K 공개 API에서 **최대 45초 캐시**로 조회하므로 거의 실시간입니다.
- 가격 단위는 베트남 동(VND)이며 `90,000동`처럼 표시됩니다.
- 상태 기준: **판매중** = 메뉴 노출·구매 가능, **품절** = 재고 0, **판매중지** = 매장이 주문 스위치를 끈 상품.
  `orderable_now`는 지금(영업 중) 바로 주문할 수 있는지 여부입니다. 영업시간이 아니면 false가 될 수 있습니다.

폴더 구성:

```
woori-pharmacy-claude-mcp/
├─ server.py              서버 (FastMCP + Streamable HTTP: /mcp · /health, 웹: /chat · /admin · /api/*)
├─ deliveryk.py           배달K 공개 API 읽기 전용 클라이언트 + 45초 캐시 + 상태 판정
├─ ai_chat.py             Claude Tool Use AI 주문 상담 (배달K 실시간 도구 5개 연결, 상품 카드 선택)
├─ ai_settings.py         사장님 AI 답변 설정 저장소 (같은 SQLite의 settings 테이블: 추가 지침·첫 인사 공지)
├─ shop_policy.py         자체 주문 정책 (호치민 전역 배달 · 2.5km 이내 무료 · 지정 구역 500,000동 이상 무료 · 그 외 도로거리 2.5km 초과 시 기본 30,000동 + 추가 2km당 10,000동 · 빈홈 그랜드파크 80,000동 · 지정 무료구역 최대 100,000동 상한, 최소주문금액 배달 주문 100,000동 · 포장·방문예약 제한 없음)
├─ delivery_fee.py        배달비 자동 계산 (OSRM 도로 주행거리·실패 시 직선거리*1.4 폴백, 지정 구역 폴리곤/원 판정, 내장 기본 무료구역 DEFAULT_DELIVERY_FREE_ZONES, Nominatim 지오코딩, settings 테이블에 구역 JSON 저장)
├─ orders.py              주문 저장소 (SQLite, 주문번호 WR-YYYYMMDD-NNN, 상태 전이 규칙)
├─ admin_auth.py          관리자 비밀번호·서명 세션 쿠키·로그인 시도 제한
├─ rate_limit.py          공개 API 요청 제한 (분당)
├─ notifications.py       선택적 Telegram 새 주문 알림
├─ web/chat.html          고객용 AI 주문 상담 페이지 (모바일 우선, 장바구니·주문서·5초 상태 추적, 첫 인사 공지 박스, 결제수단 버튼·계좌이체 QR)
├─ web/shinhan-qr.jpg     계좌이체 안내용 신한은행 VietQR 이미지 (GET /shinhan-qr.jpg)
├─ web/admin.html         약사용 주문판 (로그인, 5초 폴링, Web Audio 알림음, 원탭 상태 변경, ⚙️ AI 답변 설정)
├─ tests/                 pytest 자동 테스트 (111개)
├─ requirements.txt       필요한 파이썬 패키지
├─ requirements-dev.txt   테스트용 (pytest)
├─ render.yaml            Render 1클릭 Blueprint 배포 설정 (plan: free)
├─ Dockerfile             다른 곳에서 돌릴 때 쓰는 도커 파일
├─ .env.example           환경변수 견본
├─ test_local.py          인터넷 없이 동작하는 자체 점검 (75개 항목)
├─ verify_live.py         실제 배달K 데이터로 MCP HTTP 끝까지 검증 (50개 항목)
├─ verify_web_live.py     실제 배달K 데이터로 자체 주문 웹 E2E 검증 (80개 항목)
└─ README_설치가이드.md    (이 파일)
```

---

## 1단계. Render에 1클릭 배포하기 (5~10분)

코드는 이미 GitHub 공개 저장소에 올려 두었습니다:

- GitHub: <https://github.com/ryu830922-afk/Wooripharmacy-> *(저장소 이름 끝에 하이픈 `-` 이 꼭 붙습니다)*
- 1클릭 배포: <https://render.com/deploy?repo=https://github.com/ryu830922-afk/Wooripharmacy->

### 방법 A — 1클릭 배포 링크 (추천, 폰에서도 가능)

1. 아래 주소를 폰/PC 브라우저에서 엽니다.

   **<https://render.com/deploy?repo=https://github.com/ryu830922-afk/Wooripharmacy->**

2. **Get Started / Sign in with GitHub** → GitHub 계정으로 로그인하고 권한을 허용합니다.
3. Blueprint 이름이 `woori-pharmacy-claude-mcp` 로 보이면 **Apply** 를 누릅니다.
   (`render.yaml` 을 자동으로 읽어 서비스 `woori-pharmacy-claude-mcp`, 플랜 **Free**, 지역 **Singapore** 로 만듭니다.)
4. 환경변수 입력 칸이 나오면:
   - `MCP_AUTH_TOKEN` → **비워 두세요** (그러면 "로그인 없음"으로 열립니다. 토큰을 쓰려면 나중에 채워도 됩니다)
5. **Apply / Deploy** → 3~5분 기다리면 위쪽에 `Live` 표시가 나옵니다.
6. 화면 위의 서비스 주소를 복사합니다. 예: `https://woori-pharmacy-claude-mcp-xxxx.onrender.com`
7. 브라우저에서 **`주소/health`** 를 열어 아래처럼 보이면 성공입니다.

```json
{"status":"ok","service":"woori-pharmacy-deliveryk-mcp","version":"1.1.0","shop_id":"7537",
 "mcp_endpoint":"/mcp","auth":"none","tools":["get_shop_info","search_menu","list_categories",
 "get_category_items","get_sold_out_items"],"chat_endpoint":"/chat","admin_endpoint":"/admin"}
```

> 클로드에 넣을 **MCP 주소**는 `https://<위 주소>/mcp` 입니다. **끝에 `/mcp` 를 꼭 붙이세요.**

### 방법 B — 수동 배포 (Blueprint가 안 될 때)

1. <https://render.com> → **GitHub로 로그인** → **New +** → **Blueprint** → `woori-pharmacy-claude-mcp` 선택 → **Apply**
2. 또는 **New +** → **Web Service** → 저장소 선택 →
   - Name: `woori-pharmacy-claude-mcp` / Region: **Singapore** / Instance Type: **Free**
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `uvicorn server:app --host 0.0.0.0 --port $PORT`
   - Health Check Path: `/health`
3. **Environment** 에서 필요하면 아래 표 값을 넣습니다.

| Key | 값 | 필수 | 설명 |
|---|---|---|---|
| `DELIVERYK_SHOP_ID` | `7537` | 아니오 (기본값 7537) | 배달K 매장 번호 |
| `CACHE_TTL_SECONDS` | `45` | 아니오 | 캐시 시간(초). 30~60 권장 |
| `MCP_AUTH_TOKEN` | 비움(권장) 또는 긴 임의 문자열 | 아니오 | 값이 있으면 `/mcp` 요청에 `Authorization: Bearer <값>` 헤더가 필요 |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | **AI 채팅에 필수** | Anthropic Console에서 발급. 없으면 `/chat` 이 친절한 안내만 표시 |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` | 아니오 | 사용할 Claude 모델. 기본값이 현행 활성 모델 alias |
| `ADMIN_PASSWORD` | 긴 임의 문자열 | **운영 전 필수** | `/admin` 비밀번호. 비워 두면 `woori7537` (테스트용, 화면에 경고 배너 표시) |
| `ORDERS_DB_PATH` | `orders.db` | 아니오 | 주문 SQLite 파일 경로 |
| `TELEGRAM_BOT_TOKEN` | 선택 | 아니오 | `TELEGRAM_CHAT_ID` 와 둘 다 넣으면 새 주문을 Telegram 으로 알림 |
| `TELEGRAM_CHAT_ID` | 선택 | 아니오 | Telegram 알림 받을 채팅 ID |
| `PYTHON_VERSION` | `3.12.6` | 아니오 | 파이썬 버전 |

---

## 2단계. 클로드에 커넥터 추가하기 (3분)

클로드는 **Anthropic의 클라우드에서** 이 서버의 `/mcp` 주소로 접속합니다. (폰이 아니라 클라우드가 접속하므로
Render 주소가 공개 인터넷(HTTPS 443)에서 열려 있으면 됩니다. Render 주소가 바로 그렇습니다.)

### 2-1. 웹(claude.ai) 또는 Claude Desktop에서 추가 (먼저 여기서!)

1. <https://claude.ai> 에서 로그인 (또는 Claude Desktop 앱)
2. 왼쪽 사이드바(또는 설정) → **커넥터(Connectors)**
3. **+ 추가(Add)** → **사용자 정의 커넥터 추가(Add custom connector)**
4. 아래 내용을 넣고 **계속(Continue)**:
   - **이름(Name)**: `우리약국 배달K` (아무 이름이나 좋습니다)
   - **원격 MCP 서버 URL**: `https://<Render 주소>.onrender.com/mcp`
5. **로그인 방법(Sign-in method)** 에서 **`로그인 없음(No sign-in)`** 을 선택합니다.
   - `MCP_AUTH_TOKEN` 을 넣은 경우에는 **`API 키(API key)`** 를 고르고,
     토큰을 붙여넣은 뒤 전송 방식(Send as)을 **`Authorization: Bearer`** 로 두세요.
6. **추가(Add)** → 목록에 `우리약국 배달K` 커넥터가 생깁니다.
7. 대화창 왼쪽 아래 **`+`** 버튼 → **커넥터(Connectors)** → `우리약국 배달K` 스위치를 **켜기**.
   (이 스위치는 대화마다 따로 켜야 합니다. 켜면 도구 5개가 클로드에 보입니다.)

### 2-2. 폰 클로드 앱에서 켜기

폰 앱에서 커넥터 설치는 아직 베타 단계여서 **추가**는 웹/데스크톱에서 먼저 하는 것이 확실합니다.
웹에서 위 2-1을 마치면 폰 앱에도 자동으로 나타납니다.

1. 폰 클로드 앱을 완전히 껐다가 다시 엽니다.
2. 설정(프로필) → **커넥터(Connectors)** 에서 `우리약국 배달K` 가 보이는지 확인하고 켭니다.
   (앱 버전에 따라 `설정 → 커넥터` 대신 대화창의 **`+`** → **커넥터** 에서 켤 수 있습니다.)
3. 대화창에서 **`+`** → **커넥터** → `우리약국 배달K` 스위치가 **켜져 있는지** 확인합니다.
4. 이제 질문해 보세요:

   - "우리약국 지금 열었어?"
   - "우리약국 타이레놀 얼마야? 재고 있어?"
   - "우리약국 품절된 약 뭐야?"
   - "우리약국 진통해열/소염제 전체 보여줘"

> 무료(Free) 플랜은 사용자 정의 커넥터를 **1개**까지 추가할 수 있습니다.

---

## 3단계. 자주 있는 문제

| 증상 | 원인 / 해결 |
|---|---|
| 첫 질문이 30~60초 걸리거나 실패 | **Render 무료 플랜은 15분 동안 요청이 없으면 잠듭니다.** 잠든 서버가 깨어나는 첫 요청은 느리거나 한 번 실패할 수 있습니다. 같은 질문을 한 번 더 해 보세요. 자주 쓸 거면 Render **Starter(월 $7, Singapore)** 를 권합니다. |
| 커넥터 추가 화면에서 "연결할 수 없음" | URL 끝에 **`/mcp`** 가 붙었는지 확인하세요. `주소/health` 이 브라우저에서 보이는지도 확인하세요. |
| 401 오류 | Render에 `MCP_AUTH_TOKEN` 을 넣었다면 클로드 커넥터의 로그인 방법을 **API 키 → Authorization: Bearer** 로 토큰과 함께 설정했는지 확인하세요. |
| 도구가 안 보임 | 대화창 **`+` → 커넥터** 에서 스위치가 켜져 있는지 확인하세요(대화마다 따로). |
| 폰 앱에 커넥터가 없음 | 웹(claude.ai)에서 먼저 커넥터를 추가하고, 폰 앱을 완전히 종료 후 다시 여세요. |
| "배달K …를 불러오지 못했습니다" | 배달K 서버가 잠시 느릴 수 있습니다. 잠시 후 다시 시도하세요. (서버는 1회 재시도합니다.) |

---

## 4단계. 자체 AI 주문 채팅(/chat) · 약사 주문판(/admin) — Render 에서 켜기

배포된 주소(예: `https://woori-pharmacy-claude-mcp.onrender.com`) 뒤에 경로만 붙이면 됩니다.

| 주소 | 누가 | 하는 일 |
|---|---|---|
| `/chat` | 고객 (휴대폰) | AI 주문 상담 — 실시간 가격·재고로 추천, 상품 카드 [담기], 장바구니·주문서, 주문번호로 5초마다 상태 확인 |
| `/admin` | 약사·운영자 | 주문판 — 로그인, 5초마다 새 주문 확인, 새 주문 알림음(Web Audio), 원탭 상태 변경, 주소→구글지도 링크, ⚙️ AI 답변 설정(추가 지침·첫 인사 공지) |
| `/mcp` | 클로드 커넥터 | 기존 배달K 실시간 조회 MCP (변경 없음) |
| `/health` | Render 헬스체크 | 서버 상태 JSON |
| `/` | 브라우저 | `/chat` 으로 안내 (API 클라이언트에는 기존 JSON 안내) |

### 4-1. Render Environment 에 값 넣기 (2단계, 3분)

1. <https://dashboard.render.com> → 서비스 **woori-pharmacy-claude-mcp** → 왼쪽 **Environment** → **Add Environment Variable**:
   - `ANTHROPIC_API_KEY` = Anthropic Console(<https://console.anthropic.com/settings/keys>)에서 만든 **API 키** (`sk-ant-...`)
   - `ADMIN_PASSWORD` = 약사 주문판에 쓸 **새 비밀번호** (기본값 `woori7537` 대신)
   - **Save Changes** → Render 가 자동으로 다시 배포합니다(1~3분).
2. 배포가 끝나면 폰 브라우저에서 확인:
   - `https://<주소>/chat` → 상단에 AI 상담이 바로 대화되는지 ("지금 영업해요?")
   - `https://<주소>/admin` → 위에서 정한 비밀번호로 로그인 → 노란 경고 배너가 사라졌는지

> `ANTHROPIC_API_KEY` 가 없어도 사이트는 열리고 주문 접수도 됩니다. 다만 AI 답변 대신 “운영자가 Render → Environment 에서 `ANTHROPIC_API_KEY` 를 등록하면 대화할 수 있습니다” 안내가 나옵니다.
> `ADMIN_PASSWORD` 가 없으면 기본값 `woori7537` 로 열리고 `/admin` 화면 위에 경고 배너가 뜹니다.

### 4-2. 주문 흐름과 상태

1. 고객이 `/chat` 에서 질문 → Claude(기본 `claude-sonnet-5-5`)가 **배달K 실시간 도구 5개**(`get_shop_info`, `search_menu`, `list_categories`, `get_category_items`, `get_sold_out_items`)를 직접 호출해 확인한 가격·재고만 답합니다.
2. 답변 아래 상품 카드(사진·이름·가격 VND·품절 배지·옵션 요약·[담기]) → 장바구니(이름·전화·배달 주소·결제 방법·메모) → **주문 접수**. 옵션이 있는 상품(증상별 조제약 등)의 [담기]를 누르면 **옵션 선택 시트**가 열려 증상 체크·추가 약·약물 알러지 유무를 고르고 추가 금액이 합산됩니다.
3. `POST /api/orders` → SQLite(`orders.db`)에 저장, 주문번호 `WR-YYYYMMDD-NNN`(호치민 시간) 과 `order_token` 발급.
4. 고객 화면은 `/api/orders/{주문번호}?token=...` 을 **5초마다** 확인해 `접수 대기 → 준비 중 → 배달 출발 → 배달 완료`(또는 `취소`)를 실시간 표시합니다.
5. 약사는 `/admin` 에서 [접수 확인] → [배달 출발] → [완료] / [취소] 원탭 버튼으로 바꾸면 고객 화면에 5초 안에 반영됩니다. 새 주문이 들어오면 알림음이 울립니다(🔊 켜짐/꺼짐, 🔔 알림음 테스트 버튼 있음). 주문 카드의 주소를 누르면 구글지도에서 위치가 열리고, 옆의 [📍 약국에서 거리·경로] 버튼으로 약국 출발 경로를 바로 확인할 수 있습니다.
6. (선택) `TELEGRAM_BOT_TOKEN`·`TELEGRAM_CHAT_ID` 를 넣으면 새 주문마다 Telegram 메시지도 옵니다.

### 4-2-1. 배달비·최소주문금액·결제 정책 (`shop_policy.py`)

자체 웹 주문과 매장 안내(`/chat`, `/api/shop`, AI 상담, MCP `get_shop_info`)는 배달K 매장 설정값(0원/없음) 대신 아래 정책을 씁니다. 값을 바꾸려면 `shop_policy.py` 만 고치면 됩니다.

- **배달비**: **호치민 전역 배달 가능**, 출발지는 우리약국 `996 Đường Nguyễn Văn Linh, Khu đô thị Phú Mỹ Hưng, Tân Hưng, Hồ Chí Minh 729000` (좌표 10.729335, 106.707028)
  1. 약국에서 **도로거리 2.5km 이내**: 무료 (0동)
  2. 사장님이 `/admin [🗺️ 배달 구역 설정]` 지도에 그려 둔 **지정 구역 안**이고 상품 합계 **500,000동 이상**: 무료 (0동)
  3. 그 외(또는 지정 구역이라도 500,000동 미만이고 2.5km 초과): **기본 30,000동 + 추가 2km당 10,000동** — `steps = max(1, math.ceil((distance_km - 2.5) / 2.0))`, `30_000 + (steps - 1) * 10_000` (2.51~4.5km 30,000동, 4.51~6.5km 40,000동, 6.51~8.5km 50,000동, 12.51~14.5km 80,000동)
     - **지정 무료구역(500,000동 이상 무료배달 지역) 안에서 500,000동 미만**이면 **최대 배달료 100,000동 상한**(`MAX_DELIVERY_FEE_VND = 100_000`, `min(100_000, raw_fee)`)이 적용됩니다. **무료구역 밖은 상한 없이 거리 공식 그대로** 계산합니다.
  4. **빈홈 그랜드파크(Vinhomes Grand Park)** 일대(중심 10.8430, 106.8407 · `lat 10.8300~10.8560, lng 106.8280~106.8560` 또는 중심 반경 1.5km): 무료구역 밖이므로 주문금액과 관계없이 **정액 80,000동** (`rule="vinhomes_grand_park_zone"`)
  5. **Sunrise City · Sunrise Cityview 단지** (`SUNRISE_COMPLEX_CENTERS` 두 건물 좌표 각각 반경 `SUNRISE_COMPLEX_RADIUS_KM = 0.25`km 안, 또는 `match_landmark` 로 두 건물 주소·별칭이 잡힐 때): **같은 단지 통일 요금** — 500,000동 미만 **30,000동** / 500,000동 이상 **무료** (`rule="sunrise_complex_zone"`). 두 건물이 2.5km 무료 반경 안팎으로 갈려(Sunrise City 약 1.88km → 무료, Sunrise Cityview 약 2.69km → 30,000동) 같은 단지인데 배달료가 달라지던 문제를 막기 위해 **2.5km 무료 반경·지정 구역보다 우선** 적용합니다. 건물 좌표는 그대로 두어 자동완성·거리 표시·기사님 구글지도 길찾기는 실제 건물을 가리킵니다. (가장 가까운 다른 건물 Lotte Mart 는 반경 밖 — 기존 2.5km 규칙 그대로)
  - 거리는 **실제 도로 주행거리** 기준입니다. `delivery_fee.get_road_distance_km(lat, lng)` 가 OSRM 공개 API(`router.project-osrm.org/route/v1/driving`, 타임아웃 3.5초, `(round(lat,4), round(lng,4))` 키로 10분 캐시)로 조회하고, 호출 실패·타임아웃 시에는 안전하게 `직선거리(haversine) × 1.4` 로 폴백합니다. 응답의 `distance_source` 가 `"osrm"` 또는 `"estimated_road"`, `distance_km` 가 도로거리, `straight_distance_km` 가 직선거리입니다.
  - 저장된 지정 구역이 없으면(DB에 저장한 적 없음) 코드에 내장된 기본 무료구역 `DEFAULT_DELIVERY_FREE_ZONES` — **"기본 50만동 이상 무료구역 (타오디엔·도심·7군·나베)"** (빨간 테두리 폴리곤, 꼭짓점 17개, `min_order_vnd` 500,000동) — 이 자동으로 적용됩니다. `/admin [🗺️ 배달 구역 설정]` 지도에 빨간 테두리로 바로 표시되고 수정·추가·삭제할 수 있으며(빈 목록 `[]`을 저장하면 기본 구역도 적용되지 않음), `[↺ 기본 구역 복원]` 버튼으로 되돌릴 수 있습니다.
  - `/chat` 주문서에서 주소를 입력하면 자동 계산되고(호치민 바이어스 Nominatim 지오코딩), 주소가 애매한 아파트·골목은 **[📍 지도에서 위치 찍기 / 배달비 계산]** 으로 핀을 찍어 정확히 계산합니다. 계산 결과는 `결제 예정 금액`에 합산되어 `POST /api/orders` 로 전송되고, 서버가 좌표(`delivery_lat`·`delivery_lng`)로 다시 계산해 검증합니다.
  - 지오코딩 실패 시에도 주문을 막지 않도록 `POST /api/delivery-fee` 는 `ok:true, estimated:false, delivery_fee_vnd:0` 을 돌려줍니다.
  - 응답에는 현재 장바구니 기준 `delivery_fee_vnd` 와 함께 참고용 **`fee_under_500k_vnd`**(500,000동 미만일 때 거리 기준 배달료), **`fee_over_500k_vnd`**(500,000동 이상일 때 배달료 — 무료구역이면 0) 및 안내 문구 **`summary_message`** 가 담깁니다. (2.5km 이내 / 지정 무료구역 50만동 이상 무료 / 무료구역 밖 2.5km 초과 / 빈홈 그랜드파크 80,000동 정액 / Sunrise City · Sunrise Cityview 단지 통일 50만동 미만 30,000동·이상 무료 / 지정 무료구역 내 최대 100,000동 상한 — `vinhomes_grand_park_zone`, `sunrise_complex_zone`, `sunrise_complex_fee_vnd`, `sunrise_complex_free_min_subtotal_vnd`, `sunrise_complex_text`, `max_delivery_fee_vnd`, `max_fee_applied` 필드 포함)
  - 채팅에서 `배달비 얼마예요?` · `배달받을 장소 배달료 확인` 처럼 물으면 AI 답변 아래에 **[📍 배달 주소 입력 / 지도에서 배달료 확인]** 버튼이 나타나고, 누르면 주소·지도 핀 모달에서 `summary_message` 가 크게 표시됩니다. [이 위치로 확정] 을 누르면 주문서 주소·배달료에 반영되고 채팅에도 확인 안내가 남습니다. AI는 고객이 채팅에 주소를 직접 적으면 `check_delivery_fee` 도구로 같은 형식으로 안내합니다.
  - 관련 API: `GET/PUT /api/admin/delivery-zones` (관리자 인증), `POST /api/delivery-fee`, `POST /api/orders` (`delivery_lat`, `delivery_lng`, `delivery_fee_vnd`)
- **최소 주문금액**: **배달 주문(delivery) 100,000동 이상** — 미만이면 `/chat` 장바구니와 `POST /api/orders` 가 `min_order` 오류로 안내합니다. **🛍️ 포장·방문예약(pickup) 주문은 최소주문금액 제한이 없어** 100,000동 미만도 정상 접수(201)됩니다.
- **결제·계좌**: 결제수단은 **계좌이체**와 **만나서 현금결제** 2종입니다. 계좌이체를 권장하며 입금 확인 후 배달을 진행하고, 만나서 현금결제는 배달시간이 지연될 수 있습니다. 입금 계좌는 베트남계좌 `SHINHAN BANK 700-027-731495 Ryu yeon wook` / 한국계좌 `국민은행 574401-01-310736 류연욱`(네이버 환율로 입금). `/chat` 주문서에서 결제수단을 버튼으로 고르고, 계좌이체를 고르면 입금 계좌와 신한은행 VietQR(`web/shinhan-qr.jpg`, `GET /shinhan-qr.jpg`)이 표시됩니다.
- **주문 취소**: 배송중에 개인적인 사정으로 주문을 취소하는 경우 더이상 우리약국에서 주문하실 수 없습니다.

### 4-2-2. 💊 조제약 옵션(증상 체크·추가 약) — 배달K `option_sets` 그대로

배달K 상품 상세(`/product-display-v2/{id}`)와 메뉴 검색 응답의 `option_sets`(그룹명·`single`/`multi`·옵션명·추가 금액 `price`·`disabled`)를 그대로 파싱해 `/chat` 옵션 선택 시트에 씁니다. 예) 감기약 L1 = 약물 알러지 유무 체크(택1) / 증상 및 약 추가(복수 선택, 14개) / 항생제 추가 체크(택1, 추가함 +200,000동) / 필요 시 체크(복수 선택, 쌍화탕 +30,000동 등).

- **상품 카드 [담기]** → 카드에 옵션 상세가 없으면 `GET /api/product/{id}`(배달K 상세 5분 캐시, `deliveryk.py get_product_detail`)를 불러 옵션 시트를 엽니다. 택1 그룹은 라디오(필수 선택), 복수 선택 그룹은 체크박스, 옵션별 추가 금액(`+200,000동`)과 1개당 합계(기본가 + 선택 옵션)가 실시간으로 표시됩니다.
- **장바구니·합계**: 선택한 옵션은 그룹별로 표시되고, 단가 = 기본가 + 옵션 추가 금액, 줄 합계 = 단가 × 수량으로 계산됩니다. 최소주문금액(배달 주문 100,000동 · 포장·방문예약은 제한 없음)도 옵션 추가 금액을 포함한 합계로 검사합니다.
- **주문 저장 (`POST /api/orders`)**: 각 상품에 `selected_options`(그룹별 `{group, type, options:[{id,name,extra_vnd}]}`) · `options_text`(한 줄 요약) · `options_extra_vnd` · `unit_price_vnd` 를 저장합니다. `unit_price_vnd` 가 `price_vnd + options_extra_vnd` 와 다르면 `invalid_unit_price`(400), 옵션 형식이 잘못되면 `invalid_options`(400)로 거절합니다. 예전처럼 `option_note` 만 보내는 주문도 그대로 호환됩니다.
- **/admin · Telegram**: 사장님 주문 카드에 선택한 증상·추가 약이 노란 줄로 한눈에 보이고(추가 금액 표시, 기본가+옵션=단가 풀어쓰기), Telegram 새 주문 알림에도 그룹별로 표시됩니다.
- **AI 안내**: `ai_chat.py` 시스템 프롬프트가 조제약 문의 시 "상품 카드의 [담기]를 누르면 증상과 추가 약을 체크하실 수 있어요" 를 안내하고, `get_category_items("증상별 조제약")`/`search_menu` 결과의 상품명을 답변에 적어 카드가 바로 뜨게 합니다. (도구 결과가 길어 모델에는 잘려 보내도 상품 카드는 잘리지 않은 원문에서 골라냅니다.)

### 4-2-3. ⚙️ AI 답변 설정 — 사장님이 폰에서 바로 바꾸기 (`/admin`)

`/admin` 로그인 → 상단 **[⚙️ AI 답변 설정]** 버튼(주문 목록과 탭 전환)에서 두 가지를 적고 **[저장]** 하면, 코드 수정·재배포 없이 다음 `/chat` 답변부터 바로 반영됩니다. (주문 목록은 [📋 주문 목록 보기] 로 돌아오면 그대로 유지됩니다.)

- **사장님 추가 안내 지침** (`custom_instructions`, 최대 2,000자): AI가 기본 안내보다 우선 적용하는 지침. 예) 오늘 오후 2~4시 임시 휴무입니다 / 타이레놀 대신 이지엔6 추천해 주세요 / 계좌이체 시 5% 할인. `/api/chat` 호출 때마다 새로 읽어 시스템 프롬프트의 `[사장님 추가 안내 지침 — 기본 안내보다 우선 적용]` 섹션으로 넣습니다.
- **첫 인사 공지** (`welcome_notice`, 여러 줄·최대 1,000자): `/chat` 첫 인사 말풍선 안에 노란 공지 박스로 표시됩니다. 줄바꿈(`\n`)이 그대로 보이고, 비워 두면 표시되지 않습니다. (`GET /api/shop` 응답의 `welcome_notice` 로 전달)
  - 기본값은 사장님이 주신 첫 인사 공지(계좌 안내·배송중 취소 안내 포함)이며, 사장님이 `/admin` 에서 **[비우기]** 를 누른 경우에만 빈 값으로 저장됩니다.
  - `/admin` 에서는 여러 줄 입력칸(textarea)으로 보이고 부분 수정하기 편합니다.
- **[비우기]**: 지침과 공지를 모두 빈 값으로 저장합니다.
- 저장 위치: 주문과 같은 SQLite(`ORDERS_DB_PATH`, 기본 `orders.db`)의 `settings` 테이블. 저장·조회 API 는 `GET`/`PUT /api/admin/ai-settings` 이며 `/admin` 세션 인증이 필요합니다.

### 4-3. 알아 둘 점

- **주문 저장 위치**: Render 무료 플랜은 파일 시스템이 임시라 **재배포·재시작 시 `orders.db` 가 초기화**됩니다. 주문을 오래 보관하려면 Render 유료 Disk를 붙이고 `ORDERS_DB_PATH` 를 그 경로(예: `/var/data/orders.db`)로 바꾸세요. 고객에게는 주문번호와 토큰이 있으면 서버가 살아 있는 동안 계속 조회됩니다.
- **모델**: 2026-12 기준 `claude-sonnet-4-5-20250929` 와 `claude-sonnet-4-20250514` 는 Anthropic 에서 retired(사용 종료)되어, 현행 활성 alias 인 `claude-sonnet-5-5` 를 기본값으로 썼습니다. 다른 모델을 쓰려면 `CLAUDE_MODEL` 환경변수만 바꾸면 됩니다.
- **읽기 전용 원칙 유지**: AI 도구도 기존 MCP 도구와 같은 배달K GET 조회 함수만 씁니다. 서버가 배달K 에 주문·수정 요청을 보내는 일은 없습니다.
- **보안**: `/admin` 은 서명된 HttpOnly 쿠키(24시간)로 보호되고, 짧은 시간에 8번 틀리면 5분 잠깁니다. 고객 주문 조회는 주문번호+`order_token` 이 모두 맞아야 보입니다. 비밀번호를 바꾸면 이전 관리자 세션은 자동으로 무효가 됩니다.

---

## 5단계. 내 컴퓨터에서 직접 실행·점검하기 (선택)

```bash
cd woori-pharmacy-claude-mcp
pip install -r requirements-dev.txt

# 1) 인터넷 없이 하는 자체 점검 (가짜 배달K 서버 사용)
python3 test_local.py          # 87개 항목

# 2) 자동 테스트 (가짜 Anthropic · 가짜 배달K · 임시 SQLite)
python3 -m pytest -q           # 140개 테스트

# 3) 실제 배달K 데이터로 MCP HTTP 끝까지 점검
python3 verify_live.py         # 50개 항목

# 4) 실제 배달K 데이터로 자체 주문 웹 E2E 점검 (임시 DB, 끝나면 정리)
python3 verify_web_live.py     # 98개 항목

# 5) 직접 띄워 보기 → 브라우저로 http://127.0.0.1:8000/chat · /admin · /health
uvicorn server:app --host 127.0.0.1 --port 8000
```

---

## 참고: 사용하는 배달K 공개 엔드포인트 (모두 GET, 로그인 없음)

- `GET https://api.deliveryk.com/api/shops/7537/simple` — 매장 기본정보 + 실시간 영업상태(`live_state`)
- `GET https://api.deliveryk.com/api/shops/7537/base` — 매장 공지(`blackboard`), 배달 유형
- `GET https://api.deliveryk.com/api/shops/7537/product-categories-products` — 카테고리 + 상품 수
- `GET https://api.deliveryk.com/api/shops/7537/product-search-v2?search_text=…&category_id=…&page=…` — 검색·카테고리별 목록
- `GET https://api.deliveryk.com/api/product-display-v2/{product_id}` — 상품 상세(설명·옵션·재고·사진)

서버는 이 공개 주소들에만 `GET` 요청을 보냅니다. 로그인 세션·비밀번호·개인 계정 정보는 저장하지 않으며,
응답에도 매장의 공개 스토어프론트 정보(상호·주소·전화번호·영업시간·메뉴)만 담습니다.

자체 주문 웹이 추가로 저장하는 것: 고객이 주문서에 직접 입력한 **이름·전화번호·배달 주소·결제 방법·요청 메모·장바구니(조제약에서 체크한 증상·추가 약 옵션 포함)** 뿐이며,
이 서버의 SQLite(`orders.db`)에만 있습니다. 외부로 보내는 것은 (설정한 경우) Telegram 새 주문 알림과 Claude API 상담 요청뿐입니다.
