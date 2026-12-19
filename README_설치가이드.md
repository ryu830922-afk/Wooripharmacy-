# 우리약국(호치민) 배달K 실시간 MCP 서버 — 설치 가이드

이 폴더는 **클로드(Claude) 사용자 정의 커넥터(Custom Connector)**에 연결해,
클로드 폰 앱·웹에서 **우리약국(호치민)의 배달K 매장(shop 7537) 공개 정보를 실시간으로 물어볼 수 있게** 해 주는
Remote MCP 서버입니다. (MCP = Model Context Protocol, Streamable HTTP 방식)

> **읽기 전용**입니다. 배달K 공개 스토어프론트에 **GET 요청만** 보내며,
> 로그인·주문·결제·가격 수정·재고 변경은 절대 하지 않습니다.

---

## 0. 무엇을 물어볼 수 있나요? (도구 5개)

| 도구 | 하는 일 | 예시 질문 |
|---|---|---|
| `get_shop_info` | 지금 영업 중인지(open/closed), 영업시간(08:00~22:00), 배달 가능 시간, 공지, 최소주문금액, 배달비·배달 예상시간, 결제방법, 주소·전화번호 | "우리약국 지금 열었어?", "몇 시까지 해?", "배달비 있어?" |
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
├─ server.py              MCP 서버 (FastMCP + Streamable HTTP, /mcp · /health)
├─ deliveryk.py           배달K 공개 API 읽기 전용 클라이언트 + 45초 캐시 + 상태 판정
├─ requirements.txt       필요한 파이썬 패키지
├─ render.yaml            Render 1클릭 Blueprint 배포 설정 (plan: free)
├─ Dockerfile             다른 곳에서 돌릴 때 쓰는 도커 파일
├─ .env.example           환경변수 견본
├─ test_local.py          인터넷 없이 동작하는 자체 점검 (75개 항목)
├─ verify_live.py         실제 배달K 데이터로 MCP HTTP 끝까지 검증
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
{"status":"ok","service":"woori-pharmacy-deliveryk-mcp","version":"1.0.0","shop_id":"7537",
 "mcp_endpoint":"/mcp","auth":"none","tools":["get_shop_info","search_menu","list_categories",
 "get_category_items","get_sold_out_items"]}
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

## 4단계. 내 컴퓨터에서 직접 실행·점검하기 (선택)

```bash
cd woori-pharmacy-claude-mcp
pip install -r requirements.txt

# 1) 인터넷 없이 하는 자체 점검 (가짜 배달K 서버 사용)
python3 test_local.py          # 75개 항목

# 2) 실제 배달K 데이터로 MCP HTTP 끝까지 점검 (로컬 테스트 서버는 자동으로 꺼집니다)
python3 verify_live.py

# 3) 직접 띄워 보기 → 브라우저로 http://127.0.0.1:8000/health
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
