#!/usr/bin/env python3
"""
EPO OPS MCP Server
EPO Open Patent Services v3.2 REST API를 MCP 도구로 제공합니다.

인증: OAuth 2.0 Client Credentials (Bearer Token)
토큰 유효시간: 약 20분 → 자동 갱신 처리
"""
import truststore
import os
import sys
import json
import time
import logging
import asyncio
import urllib.parse
from typing import Any, Optional
from functools import lru_cache

truststore.inject_into_ssl()

try:
    import httpx
except ImportError:
    print("ERROR: httpx 패키지가 필요합니다. 'pip install httpx' 실행 후 재시도하세요.", file=sys.stderr)
    sys.exit(1)

try:
    import mcp.server.stdio
    import mcp.types as types
    from mcp.server import Server
    from mcp.server.models import InitializationOptions
    from mcp.server.lowlevel.server import NotificationOptions
except ImportError:
    try:
        import mcp.server.stdio
        import mcp.types as types
        from mcp.server import Server
        from mcp.server.models import InitializationOptions
        # 구버전 SDK: NotificationOptions가 없을 수 있음 → fallback
        NotificationOptions = None
    except ImportError:
        print("ERROR: mcp 패키지가 필요합니다. 'pip install mcp' 실행 후 재시도하세요.", file=sys.stderr)
        sys.exit(1)

# ── 로깅 설정 ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [EPO-OPS-MCP] %(levelname)s %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("epo-ops-mcp")

# ── 상수 ───────────────────────────────────────────────────────────────────────
OPS_BASE       = "https://ops.epo.org"
TOKEN_URL      = f"{OPS_BASE}/3.2/auth/accesstoken"
SEARCH_URL     = f"{OPS_BASE}/rest-services/published-data/search"
BIBLIO_URL     = f"{OPS_BASE}/rest-services/published-data/publication"
FAMILY_URL     = f"{OPS_BASE}/rest-services/family/publication"
LEGAL_URL      = f"{OPS_BASE}/rest-services/legal"
NUMBER_URL     = f"{OPS_BASE}/rest-services/number-service"
RESULT_LIMIT   = 500      # 검색 결과 최대 건수 제한
PAGE_MAX       = 100      # 1회 요청 최대 건수 (OPS 제한)
TOKEN_MARGIN   = 60       # 토큰 만료 전 갱신 여유 (초)

# ── 토큰 캐시 ──────────────────────────────────────────────────────────────────
_token_cache: dict[str, Any] = {
    "access_token": None,
    "expires_at": 0.0,
}


async def get_access_token(consumer_key: str, consumer_secret: str) -> str:
    """
    OAuth2 Client Credentials 흐름으로 Bearer Token을 발급·갱신합니다.
    토큰은 인메모리에 캐시되며 만료 1분 전에 자동 갱신됩니다.
    """
    now = time.time()
    if _token_cache["access_token"] and now < _token_cache["expires_at"] - TOKEN_MARGIN:
        return _token_cache["access_token"]

    import base64
    credentials = base64.b64encode(f"{consumer_key}:{consumer_secret}".encode()).decode()

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            TOKEN_URL,
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials"},
        )

    if resp.status_code != 200:
        raise RuntimeError(
            f"EPO OPS 인증 실패 ({resp.status_code}): {resp.text[:200]}"
        )

    data = resp.json()
    _token_cache["access_token"] = data["access_token"]
    _token_cache["expires_at"] = now + float(data.get("expires_in", 1199))
    logger.info("EPO OPS 토큰 발급 완료 (유효: %ss)", data.get("expires_in", "?"))
    return _token_cache["access_token"]


def _get_credentials() -> tuple[str, str]:
    """환경변수에서 API 자격증명을 읽습니다."""
    key    = os.environ.get("EPO_OPS_KEY", "").strip()
    secret = os.environ.get("EPO_OPS_SECRET", "").strip()
    if not key or not secret:
        raise RuntimeError(
            "EPO_OPS_KEY / EPO_OPS_SECRET 환경변수가 설정되지 않았습니다. "
            "MCP 설정 파일의 env 항목을 확인해주세요."
        )
    return key, secret


async def _ops_get(path: str, params: Optional[dict] = None, range_header: Optional[str] = None) -> dict:
    """EPO OPS REST API GET 요청 헬퍼."""
    key, secret = _get_credentials()
    token = await get_access_token(key, secret)

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if range_header:
        headers["X-OPS-Range"] = range_header

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(
            f"{OPS_BASE}{path}",
            params=params,
            headers=headers,
        )

    # 401: 토큰 만료 → 1회 재시도
    if resp.status_code == 401:
        _token_cache["access_token"] = None
        token = await get_access_token(key, secret)
        headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{OPS_BASE}{path}",
                params=params,
                headers=headers,
            )

    if resp.status_code not in (200, 206):
        _handle_ops_error(resp)

    return resp.json()


def _handle_ops_error(resp: httpx.Response) -> None:
    """OPS 에러 응답을 사람이 읽기 쉬운 메시지로 변환합니다."""
    code = resp.status_code
    text = resp.text[:400]
    messages = {
        400: f"CQL 문법 오류 또는 잘못된 요청 (400): {text}",
        401: f"인증 실패 (401) - API 키·시크릿을 확인하세요: {text}",
        403: f"Fair Use 정책 위반 또는 할당량 초과 (403): {text}",
        404: f"요청한 리소스를 찾을 수 없습니다 (404): {text}",
        408: f"요청 시간 초과 (408) - CQL을 단순하게 수정하거나 범위를 줄여보세요: {text}",
        413: f"요청이 모호합니다 (413): {text}",
        503: f"서버 자원 부족 (503) - 요청 범위를 줄이세요: {text}",
    }
    raise RuntimeError(messages.get(code, f"EPO OPS 오류 ({code}): {text}"))


def _parse_search_result(data: dict) -> dict:
    """
    검색 응답(JSON) → 정제된 결과 딕셔너리로 변환.

    실제 EPO OPS 검색 응답 구조 (BadgerFish JSON):
      ops:world-patent-data
        → ops:biblio-search
            @total-result-count, @range-begin, @range-end
            → ops:search-result
                → exchange-documents
                    → exchange-document[]
                        @family-id, @country, @doc-number, @kind
                        → bibliographic-data
                            → application-reference [@is-representative]
                            → publication-reference / invention-title /
                               parties / patent-classifications

    대표 공보 선정 로직 (Espacenet 동일):
      1. application-reference[@is-representative="YES"] 가 있는 공보
      2. 없으면 family-id별 국가 우선순위: KR > US > EP > WO > JP > CN > 기타
      3. 동일 family-id 내 중복은 제거 (대표 1건만 유지)
    """
    # 국가 우선순위 (낮을수록 높은 우선순위)
    COUNTRY_PRIORITY = {"KR": 0, "US": 1, "EP": 2, "WO": 3, "JP": 4, "CN": 5}
    DEFAULT_PRIORITY = 99

    try:
        wpd = data.get("ops:world-patent-data", {})
        bs  = wpd.get("ops:biblio-search", {})

        total       = int(bs.get("@total-result-count", 0))
        range_begin = int(bs.get("@range-begin", 1))
        range_end_raw = bs.get("@range-end", "")
        range_end = int(range_end_raw) if range_end_raw and range_end_raw != "0" \
                    else min(range_begin + 24, total)

        sr = bs.get("ops:search-result", {})

        # ── exchange-document 목록 수집 ───────────────────────────
        ex_docs = sr.get("exchange-documents", {})
        if isinstance(ex_docs, list):
            all_docs = []
            for blk in ex_docs:
                d = blk.get("exchange-document", [])
                all_docs.extend(d if isinstance(d, list) else [d])
            docs = all_docs
        else:
            d = ex_docs.get("exchange-document", [])
            docs = d if isinstance(d, list) else [d]

        # ── 각 doc 파싱 → 후보 목록 ─────────────────────────────
        candidates = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue

            family_id   = doc.get("@family-id", "")
            country_top = doc.get("@country", "")
            num_top     = doc.get("@doc-number", "")
            kind_top    = doc.get("@kind", "")

            bib = doc.get("bibliographic-data", {})

            # is-representative: application-reference 속성에서 읽기
            app_ref = bib.get("application-reference", {})
            if not isinstance(app_ref, dict):
                app_ref = {}
            is_rep = app_ref.get("@is-representative", "NO").upper() == "YES"

            # pub-ref (날짜, epodoc 번호)
            pub_ids = bib.get("publication-reference", {}).get("document-id", [])
            if not isinstance(pub_ids, list):
                pub_ids = [pub_ids]
            epodoc_id = next((d for d in pub_ids
                              if isinstance(d, dict) and d.get("@document-id-type") == "epodoc"), {})
            docdb_id  = next((d for d in pub_ids
                              if isinstance(d, dict) and d.get("@document-id-type") == "docdb"), {})

            raw_date = (epodoc_id.get("date", {}).get("$", "")
                        or docdb_id.get("date", {}).get("$", ""))
            pub_date = (f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
                        if len(raw_date) == 8 else raw_date)

            epodoc_num  = epodoc_id.get("doc-number", {}).get("$", "") or f"{country_top}{num_top}"
            display_num = f"{country_top}{num_top}{kind_top}".strip() or epodoc_num

            # 제목
            titles = bib.get("invention-title", [])
            if not isinstance(titles, list):
                titles = [titles]
            title_en  = next((t.get("$", "") for t in titles
                              if isinstance(t, dict) and t.get("@lang") == "en"), "")
            title_any = titles[0].get("$", "") if titles and isinstance(titles[0], dict) else ""
            title = title_en or title_any

            # 출원인
            app_el = bib.get("parties", {}).get("applicants", {}).get("applicant", [])
            if not isinstance(app_el, list):
                app_el = [app_el]
            applicants = [a.get("applicant-name", {}).get("name", {}).get("$", "")
                          for a in app_el if isinstance(a, dict)]
            applicant = "; ".join(filter(None, applicants))

            # 발명자
            inv_el = bib.get("parties", {}).get("inventors", {}).get("inventor", [])
            if not isinstance(inv_el, list):
                inv_el = [inv_el]
            inventors = [i.get("inventor-name", {}).get("name", {}).get("$", "")
                         for i in inv_el if isinstance(i, dict)]
            inventor = "; ".join(filter(None, inventors[:3]))

            # CPC
            cls_el = bib.get("patent-classifications", {}).get("patent-classification", [])
            if not isinstance(cls_el, list):
                cls_el = [cls_el]
            cpcs = list({
                (c.get("section", {}).get("$", "")
                 + c.get("class", {}).get("$", "")
                 + c.get("subclass", {}).get("$", ""))
                for c in cls_el if isinstance(c, dict)
            } - {""})[:5]

            candidates.append({
                "family_id":   family_id,
                "number":      display_num,
                "epodoc":      epodoc_num,
                "title":       title,
                "applicant":   applicant or "미상",
                "inventor":    inventor,
                "pub_date":    pub_date,
                "cpc":         sorted(cpcs),
                "country":     country_top,
                "is_rep":      is_rep,
                "country_pri": COUNTRY_PRIORITY.get(country_top, DEFAULT_PRIORITY),
            })

        # ── 패밀리별 대표 공보 선정 ──────────────────────────────
        # family_id가 없는 경우 각 doc을 독립 항목으로 처리
        family_best: dict[str, dict] = {}
        no_family: list[dict] = []

        for c in candidates:
            fid = c["family_id"]
            if not fid:
                no_family.append(c)
                continue
            if fid not in family_best:
                family_best[fid] = c
            else:
                prev = family_best[fid]
                # is-representative 우선, 그 다음 국가 우선순위
                if (c["is_rep"] and not prev["is_rep"]) or \
                   (c["is_rep"] == prev["is_rep"] and c["country_pri"] < prev["country_pri"]):
                    family_best[fid] = c

        # 원래 검색 결과 순서 유지: candidates 순서대로 대표 선정된 것만 추출
        seen_families: set[str] = set()
        patents = []
        for c in candidates:
            fid = c["family_id"]
            if not fid:
                patents.append(c)
                continue
            if fid in seen_families:
                continue
            if family_best.get(fid, {}).get("epodoc") == c["epodoc"] or \
               family_best[fid] == c:
                patents.append(family_best[fid])
                seen_families.add(fid)

        # 내부용 필드 제거
        clean_patents = []
        for p in patents:
            clean_patents.append({k: v for k, v in p.items()
                                  if k not in ("is_rep", "country_pri", "country")})

        return {
            "total":       total,
            "range_begin": range_begin,
            "range_end":   range_end,
            "count":       len(clean_patents),
            "patents":     clean_patents,
        }

    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("결과 파싱 오류: %s", exc)
        return {"total": 0, "range_begin": 1, "range_end": 0, "count": 0, "patents": []}


# ══════════════════════════════════════════════════════════════════════════════
# MCP 서버 정의
# ══════════════════════════════════════════════════════════════════════════════
server = Server("epo-ops-mcp")


@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    return [

        types.Tool(
            name="epo_search",
            description=(
                "EPO OPS published-data 검색. CQL 검색식으로 특허를 검색합니다.\n"
                "총 결과가 500건을 초과하면 검색식 한정을 요청합니다.\n"
                "EPO OPS CQL 예시:\n"
                "  pa=Samsung and cpc=/low H01L and pd>=2022\n"
                "  ta all \"solid state battery\" and pn=KR\n"
                "  (pa=Samsung or pa=LG) and pd within \"20220101 20241231\""
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "cql": {
                        "type": "string",
                        "description": "CQL 검색식 (EPO OPS v3.2 문법)"
                    },
                    "range_begin": {
                        "type": "integer",
                        "description": "결과 시작 번호 (기본: 1)",
                        "default": 1
                    },
                    "range_end": {
                        "type": "integer",
                        "description": "결과 종료 번호 (기본: 25, 최대: 100)",
                        "default": 25
                    },
                    "constituents": {
                        "type": "string",
                        "description": "응답 구성 요소: biblio | abstract | biblio,abstract",
                        "default": "biblio"
                    }
                },
                "required": ["cql"]
            }
        ),

        types.Tool(
            name="epo_get_biblio",
            description="공개번호로 특허 서지 정보(제목/출원인/발명자/분류/우선권 등)를 조회합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "number": {
                        "type": "string",
                        "description": "epodoc 형식 공개번호 예: EP1000000, KR102345678, US11234567B2"
                    },
                    "include_abstract": {
                        "type": "boolean",
                        "description": "초록 포함 여부 (기본: false)",
                        "default": False
                    }
                },
                "required": ["number"]
            }
        ),

        types.Tool(
            name="epo_get_family",
            description="공개번호로 특허 패밀리(동일 발명의 각국 출원 목록)를 조회합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "number": {
                        "type": "string",
                        "description": "epodoc 형식 공개번호 예: EP1000000"
                    },
                    "include_biblio": {
                        "type": "boolean",
                        "description": "패밀리 각 구성원의 서지 정보 포함 여부 (기본: false)",
                        "default": False
                    }
                },
                "required": ["number"]
            }
        ),

        types.Tool(
            name="epo_get_legal",
            description="특허의 법적 상태(등록·소멸·이전·심판 등)를 조회합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "number": {
                        "type": "string",
                        "description": "epodoc 형식 공개번호 예: EP1000000"
                    }
                },
                "required": ["number"]
            }
        ),

        types.Tool(
            name="epo_number_convert",
            description="특허번호를 원본 형식 → epodoc / docdb 형식으로 변환합니다.",
            inputSchema={
                "type": "object",
                "properties": {
                    "number": {
                        "type": "string",
                        "description": "변환할 특허번호 (원본 형식, 예: US.(08/921,321).19970829)"
                    },
                    "input_format": {
                        "type": "string",
                        "enum": ["original", "docdb", "epodoc"],
                        "description": "입력 번호 형식 (기본: original)",
                        "default": "original"
                    },
                    "output_format": {
                        "type": "string",
                        "enum": ["epodoc", "docdb"],
                        "description": "출력 번호 형식 (기본: epodoc)",
                        "default": "epodoc"
                    },
                    "reference_type": {
                        "type": "string",
                        "enum": ["publication", "application", "priority"],
                        "description": "번호 유형 (기본: publication)",
                        "default": "publication"
                    }
                },
                "required": ["number"]
            }
        ),

    ]


# ── epo_search ────────────────────────────────────────────────────────────────
@server.call_tool()
async def handle_call_tool(name: str, arguments: dict) -> list[types.TextContent]:

    if name == "epo_search":
        cql          = arguments["cql"].strip()
        range_begin  = max(1, int(arguments.get("range_begin", 1)))
        range_end    = min(range_begin + PAGE_MAX - 1, int(arguments.get("range_end", 25)))
        constituents = arguments.get("constituents", "biblio")

        # 범위 안전 처리
        if range_end > RESULT_LIMIT:
            range_end = RESULT_LIMIT

        path   = f"/rest-services/published-data/search/{constituents}"
        params = {"q": cql}

        data = await _ops_get(path, params=params, range_header=f"{range_begin}-{range_end}")
        result = _parse_search_result(data)

        total = result["total"]

        # ── 500건 초과 경고 ────────────────────────────────────
        if total > RESULT_LIMIT:
            warning = (
                f"\n⚠️  **검색 결과 초과 경고**\n"
                f"총 {total:,}건이 검색되었으나 본 시스템은 **{RESULT_LIMIT}건으로 제한**합니다.\n\n"
                f"아래 방법으로 검색 범위를 한정해 주세요:\n"
                f"  1. 날짜 범위 추가/축소: `pd within \"20230101 20241231\"`\n"
                f"  2. CPC 분류코드 세분화: `cpc=/low H01L21` (서브클래스 지정)\n"
                f"  3. 국가 한정: `pn=KR`, `pn=EP`\n"
                f"  4. 출원인 지정: `pa=\"회사명\"`\n"
                f"  5. 키워드 추가: `ti all \"specific keyword\"`\n\n"
                f"현재 조회 범위: {range_begin}–{range_end} / {total:,}건\n"
            )
            summary = warning + _format_search_result(result, cql)
        else:
            summary = _format_search_result(result, cql)

        return [types.TextContent(type="text", text=summary)]

    # ── epo_get_biblio ────────────────────────────────────────
    elif name == "epo_get_biblio":
        number   = arguments["number"].strip()
        with_abs = arguments.get("include_abstract", False)
        const    = "biblio,abstract" if with_abs else "biblio"
        path     = f"/rest-services/published-data/publication/epodoc/{urllib.parse.quote(number)}/{const}"

        data   = await _ops_get(path)
        result = _format_biblio(data, number)
        return [types.TextContent(type="text", text=result)]

    # ── epo_get_family ────────────────────────────────────────
    elif name == "epo_get_family":
        number       = arguments["number"].strip()
        with_biblio  = arguments.get("include_biblio", False)
        const        = "biblio" if with_biblio else ""
        suffix       = f"/{const}" if const else ""
        path         = f"/rest-services/family/publication/epodoc/{urllib.parse.quote(number)}{suffix}"

        data   = await _ops_get(path)
        result = _format_family(data, number)
        return [types.TextContent(type="text", text=result)]

    # ── epo_get_legal ─────────────────────────────────────────
    elif name == "epo_get_legal":
        number = arguments["number"].strip()
        path   = f"/rest-services/legal/publication/epodoc/{urllib.parse.quote(number)}"

        data   = await _ops_get(path)
        result = _format_legal(data, number)
        return [types.TextContent(type="text", text=result)]

    # ── epo_number_convert ────────────────────────────────────
    elif name == "epo_number_convert":
        number     = arguments["number"].strip()
        in_fmt     = arguments.get("input_format", "original")
        out_fmt    = arguments.get("output_format", "epodoc")
        ref_type   = arguments.get("reference_type", "publication")
        path       = f"/rest-services/number-service/{ref_type}/{in_fmt}/{urllib.parse.quote(number)}/{out_fmt}"

        data   = await _ops_get(path)
        result = json.dumps(data, ensure_ascii=False, indent=2)
        return [types.TextContent(type="text", text=f"번호 변환 결과:\n```json\n{result}\n```")]

    else:
        return [types.TextContent(type="text", text=f"알 수 없는 도구: {name}")]


# ── 포매터 ────────────────────────────────────────────────────────────────────
def _format_search_result(result: dict, cql: str) -> str:
    lines = [
        f"## EPO OPS 검색 결과",
        f"- CQL: `{cql}`",
        f"- 총 건수: **{result['total']:,}건** | 조회 범위: {result['range_begin']}–{result['range_end']} | 반환: {result['count']}건",
        "",
    ]
    for i, p in enumerate(result["patents"], 1):
        cpc_str = ", ".join(p["cpc"]) if p["cpc"] else "-"
        lines += [
            f"### {i}. {p['number']}",
            f"- **패밀리ID**: {p.get('family_id', '-')}",
            f"- **제목**: {p['title'] or '(없음)'}",
            f"- **출원인**: {p['applicant']}",
            f"- **발명자**: {p['inventor'] or '-'}",
            f"- **공개일**: {p['pub_date'] or '-'}",
            f"- **CPC**: {cpc_str}",
            f"- **Espacenet**: https://worldwide.espacenet.com/patent/search?q=pn%3D{p['epodoc']}",
            "",
        ]
    return "\n".join(lines)


def _format_biblio(data: dict, number: str) -> str:
    try:
        raw = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        raw = str(data)
    return f"## EPO OPS 서지 정보 — {number}\n\n```json\n{raw[:8000]}\n```"


def _format_family(data: dict, number: str) -> str:
    try:
        raw = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        raw = str(data)
    return f"## EPO OPS 패밀리 정보 — {number}\n\n```json\n{raw[:8000]}\n```"


def _format_legal(data: dict, number: str) -> str:
    try:
        raw = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        raw = str(data)
    return f"## EPO OPS 법적 상태 — {number}\n\n```json\n{raw[:8000]}\n```"


# ── 진입점 ────────────────────────────────────────────────────────────────────
async def main():
    logger.info("EPO OPS MCP Server 시작 중...")
    logger.info("EPO_OPS_KEY  : %s", "설정됨" if os.environ.get("EPO_OPS_KEY") else "미설정 ⚠️")
    logger.info("EPO_OPS_SECRET: %s", "설정됨" if os.environ.get("EPO_OPS_SECRET") else "미설정 ⚠️")

    # NotificationOptions 처리: SDK 버전에 따라 분기
    if NotificationOptions is not None:
        notification_opts = NotificationOptions(tools_changed=True)
        capabilities = server.get_capabilities(
            notification_options=notification_opts,
            experimental_capabilities={},
        )
    else:
        # 구버전 SDK fallback: get_capabilities 인자 없이 호출
        try:
            capabilities = server.get_capabilities(
                notification_options=None,
                experimental_capabilities={},
            )
        except (TypeError, AttributeError):
            capabilities = server.get_capabilities()

    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="epo-ops-mcp",
                server_version="1.0.0",
                capabilities=capabilities,
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
