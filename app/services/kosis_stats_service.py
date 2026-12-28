"""통계청 KOSIS 산업 통계 수집: 제품·산업 키워드 → 통계표 검색 → 관련 분류 선택 → 최근 수치.

KOSIS 통합 검색은 자유 검색이라 잡음이 많다(예: '가방' → 수출물가·작업환경 표).
그래서 (1) 최근까지 갱신되는 표만 남기고 (2) 표의 분류 이름에 제품·상위 품목명이 실제로 있는 줄만 고르며
(3) Claude 를 쓸 수 있으면 '캐리어 → 가방'처럼 통계 분류 이름으로 바꾸는 일과 줄 선택을 맡긴다.
수치는 KOSIS 응답을 그대로 옮기고, 증감률만 이 모듈에서 계산한다.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.models.base import utcnow_naive
from app.models.collection import RawSourceItem
from app.models.project import Project
from app.schemas.common import SectionCode
from app.services.project_labels import market_label

logger = logging.getLogger(__name__)

KOSIS_PROVIDER = "KOSIS"
KOSIS_CHANNEL = "kosis_stats"
KOSIS_SOURCE_LABEL = "통계청 KOSIS"

MAX_SEARCH_KEYWORDS = 5
MAX_CANDIDATE_TABLES = 6
MAX_SERIES = 3
MAX_ITEMS_PER_OBJECT_FOR_LLM = 40
# 오래전에 끊긴 표는 시장 환경 근거로 쓰지 않는다 (현재 연도 기준 몇 년 전까지 갱신된 표만)
MAX_STALE_YEARS = 2
# 연 → 분기 → 월 순으로 시도한다 (prdSe 코드, 받을 기간 수)
PERIOD_ATTEMPTS: tuple[tuple[str, int], ...] = (("Y", 5), ("Q", 8), ("M", 12))
TOTAL_ITEM_NAMES = ("계", "합계", "전체", "총계", "전국", "소계", "total")

LogFn = Callable[[str], Awaitable[None]]


@dataclass
class TableMeta:
    org_id: str
    tbl_id: str
    tbl_nm: str
    stat_nm: str = ""
    org_nm: str = ""
    link_url: str = ""
    end_prd: str = ""
    # 분류(objL1, objL2 … 순서) : [{"obj_id", "obj_nm", "items": [{"id", "name", "up"}]}]
    objects: list[dict[str, Any]] = field(default_factory=list)
    # 항목(ITEM) : [{"id", "name", "unit"}]
    items: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SeriesChoice:
    table: TableMeta
    item_id: str
    codes: dict[str, str]  # OBJ_ID -> ITM_ID
    reason: str = ""

    def object_codes(self) -> list[str]:
        return [self.codes[o["obj_id"]] for o in self.table.objects]

    def item(self) -> dict[str, Any]:
        return next((i for i in self.table.items if i["id"] == self.item_id), {"id": self.item_id, "name": "", "unit": ""})

    def labels(self) -> list[tuple[str, str]]:
        out = []
        for obj in self.table.objects:
            code = self.codes.get(obj["obj_id"])
            name = next((i["name"] for i in obj["items"] if i["id"] == code), code or "")
            out.append((obj["obj_nm"], name))
        return out


def _clean_product(project: Project) -> str:
    product = (project.product_name or "").strip()
    brand = (project.brand_name or "").strip()
    if brand and product.startswith(brand):
        product = product[len(brand):].strip()
    return product


def base_search_keywords(project: Project) -> list[str]:
    """Claude 없이도 쓸 수 있는 기본 검색어: 제품 카테고리, 제품명, 산업군(구분자 분리)."""
    words: list[str] = []
    category = getattr(project, "product_category", None) or ""
    for raw in [category, _clean_product(project), project.industry_category or ""]:
        for part in re.split(r"[/,·|]", raw):
            part = part.strip()
            if len(part) >= 2 and part not in words:
                words.append(part)
    return words[:MAX_SEARCH_KEYWORDS]


def _year_of(prd: str | None) -> int | None:
    m = re.match(r"\s*(\d{4})", str(prd or ""))
    return int(m.group(1)) if m else None


def rank_candidate_tables(
    results_by_keyword: dict[str, list[dict[str, Any]]],
    *,
    current_year: int,
    limit: int = MAX_CANDIDATE_TABLES,
) -> list[TableMeta]:
    """검색 결과를 표 단위로 합쳐 고른다: 최근 갱신된 표만, 추천표(REC_TBL_SE=Y)·여러 검색어에 걸린 표·최신 표 순."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    hits: dict[tuple[str, str], int] = {}
    for rows in results_by_keyword.values():
        for r in rows:
            org, tbl = str(r.get("ORG_ID") or "").strip(), str(r.get("TBL_ID") or "").strip()
            if not org or not tbl:
                continue
            end_year = _year_of(r.get("END_PRD_DE"))
            if end_year is None or end_year < current_year - MAX_STALE_YEARS:
                continue
            key = (org, tbl)
            merged.setdefault(key, r)
            hits[key] = hits.get(key, 0) + 1

    def score(key: tuple[str, str]) -> tuple[int, int, str]:
        r = merged[key]
        return (1 if str(r.get("REC_TBL_SE") or "").upper() == "Y" else 0, hits[key], str(r.get("END_PRD_DE") or ""))

    ordered = sorted(merged, key=score, reverse=True)[:limit]
    return [
        TableMeta(
            org_id=k[0],
            tbl_id=k[1],
            tbl_nm=str(merged[k].get("TBL_NM") or ""),
            stat_nm=str(merged[k].get("STAT_NM") or ""),
            org_nm=str(merged[k].get("ORG_NM") or ""),
            link_url=_https(str(merged[k].get("LINK_URL") or "")),
            end_prd=str(merged[k].get("END_PRD_DE") or ""),
        )
        for k in ordered
    ]


def _https(url: str) -> str:
    url = url.strip()
    if url.startswith("http://kosis.kr"):
        url = "https://" + url[len("http://"):]
    # 혹시라도 인증키가 섞인 주소는 저장하지 않는다
    return "" if "apikey=" in url.lower() else url


def apply_meta(table: TableMeta, meta_rows: list[dict[str, Any]]) -> TableMeta:
    objects: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    for r in meta_rows:
        obj_id = str(r.get("OBJ_ID") or "").strip()
        itm_id = str(r.get("ITM_ID") or "").strip()
        if not obj_id or not itm_id:
            continue
        if obj_id == "ITEM":
            items.append({"id": itm_id, "name": str(r.get("ITM_NM") or ""), "unit": str(r.get("UNIT_NM") or "")})
            continue
        obj = objects.setdefault(obj_id, {"obj_id": obj_id, "obj_nm": str(r.get("OBJ_NM") or obj_id), "items": []})
        obj["items"].append({"id": itm_id, "name": str(r.get("ITM_NM") or ""), "up": r.get("UP_ITM_ID")})
    table.objects = list(objects.values())
    table.items = items
    return table


def _norm(text: str) -> str:
    return re.sub(r"[\s·ㆍ/()\-]", "", text or "").lower()


def _total_item(obj: dict[str, Any]) -> dict[str, Any] | None:
    for it in obj["items"]:
        if _norm(it["name"]) in {_norm(n) for n in TOTAL_ITEM_NAMES}:
            return it
    top = [it for it in obj["items"] if not it.get("up")]
    return (top or obj["items"] or [None])[0]


def pick_series_by_keyword(table: TableMeta, keywords: list[str]) -> SeriesChoice | None:
    """분류 이름에 검색어가 그대로 들어 있는 줄을 고른다. 나머지 분류는 '계/합계'로 둔다. 없으면 None."""
    if not table.objects or not table.items:
        return None
    norm_keys = [_norm(k) for k in keywords if len(_norm(k)) >= 2]
    codes: dict[str, str] = {}
    matched = False
    for obj in table.objects:
        hit = next(
            (it for it in obj["items"] if any(k == _norm(it["name"]) or k in _norm(it["name"]) for k in norm_keys)),
            None,
        )
        chosen = hit or _total_item(obj)
        if not chosen:
            return None
        matched = matched or bool(hit)
        codes[obj["obj_id"]] = chosen["id"]
    if not matched:
        return None
    return SeriesChoice(table=table, item_id=table.items[0]["id"], codes=codes, reason="분류 이름 일치")


def validate_llm_choice(tables: list[TableMeta], raw: dict[str, Any]) -> SeriesChoice | None:
    """Claude 가 고른 줄이 실제 표의 항목·분류 코드인지 확인한다. 하나라도 없는 코드면 버린다."""
    tbl = next(
        (t for t in tables if t.tbl_id == str(raw.get("tbl_id") or "").strip() and t.org_id == str(raw.get("org_id") or "").strip()),
        None,
    )
    if not tbl or not tbl.items:
        return None
    item_id = str(raw.get("item_id") or "").strip()
    if item_id not in {i["id"] for i in tbl.items}:
        return None
    given = raw.get("codes") if isinstance(raw.get("codes"), dict) else {}
    codes: dict[str, str] = {}
    for obj in tbl.objects:
        code = str(given.get(obj["obj_id"]) or "").strip()
        if code not in {i["id"] for i in obj["items"]}:
            fallback = _total_item(obj)
            if not fallback:
                return None
            code = fallback["id"]
        codes[obj["obj_id"]] = code
    return SeriesChoice(table=tbl, item_id=item_id, codes=codes, reason=str(raw.get("reason") or "")[:200])


def _table_digest(t: TableMeta) -> dict[str, Any]:
    return {
        "org_id": t.org_id,
        "tbl_id": t.tbl_id,
        "table": t.tbl_nm,
        "survey": t.stat_nm,
        "items": [{"id": i["id"], "name": i["name"], "unit": i["unit"]} for i in t.items[:15]],
        "objects": [
            {
                "obj_id": o["obj_id"],
                "name": o["obj_nm"],
                "values": [{"id": i["id"], "name": i["name"]} for i in o["items"][:MAX_ITEMS_PER_OBJECT_FOR_LLM]],
            }
            for o in t.objects
        ],
    }


def keyword_prompt(project: Project) -> str:
    return (
        f"제품: {_clean_product(project)} / 제품 카테고리: {market_label(project)} / 산업군: {project.industry_category} / 브랜드: {project.brand_name}\n"
        "통계청 KOSIS 통합검색에 넣을 검색어를 골라줘. KOSIS 통계는 브랜드·제품명이 아니라 "
        "'가방', '여행', '온라인쇼핑', '소매판매'처럼 통계 분류 이름으로 잡혀 있다. "
        "이 제품의 시장 규모·판매·수요를 보여 줄 통계 분류 이름 위주로 최대 4개.\n"
        '반환 JSON: {"keywords": ["..."]}'
    )


def series_prompt(project: Project, tables: list[TableMeta]) -> str:
    return (
        f"제품: {_clean_product(project)} / 제품 카테고리: {market_label(project)} / 산업군: {project.industry_category}\n"
        "아래 통계청 KOSIS 통계표 중에서 이 제품의 국내 시장 환경(거래액·판매액·생산·수입·소비 지출 등)을 "
        f"보여 주는 줄을 최대 {MAX_SERIES}개 골라줘.\n"
        "규칙: 제품이 속한 가장 가까운 분류(예: 캐리어 → 가방)를 고르고, 제품과 관계없는 분류는 '계/합계'를 고른다. "
        "제품과 관련된 분류가 하나도 없는 표는 고르지 않는다. 관련 표가 없으면 빈 배열.\n"
        "같은 조사의 다른 표에서 같은 수치(예: 같은 상품군의 거래액 합계)를 여러 번 고르지 말고, "
        "서로 다른 관점(상품군 거래액, 여행·이용 수요, 소비 지출 등)을 고른다.\n"
        "item_id 는 items 의 id, codes 는 objects 의 obj_id → values 의 id.\n"
        f"통계표:\n{json.dumps([_table_digest(t) for t in tables], ensure_ascii=False)}\n\n"
        '반환 JSON: {"series": [{"org_id": "..", "tbl_id": "..", "item_id": "..", "codes": {"A": ".."}, "reason": "한 줄"}]}'
    )


def _to_number(raw: Any) -> float | None:
    try:
        return float(str(raw).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _fmt_number(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 100 or v == int(v) else f"{v:,.2f}".rstrip("0").rstrip(".")


def _fmt_period(prd: str, period_type: str) -> str:
    prd = str(prd)
    if period_type == "M" and len(prd) == 6:
        return f"{prd[:4]}.{prd[4:]}"
    if period_type == "Q" and len(prd) >= 5:
        return f"{prd[:4]} {prd[-1]}분기"
    return prd


def build_source_item(project_id: str, choice: SeriesChoice, rows: list[dict[str, Any]], period_type: str) -> RawSourceItem | None:
    points = sorted(
        ((str(r.get("PRD_DE") or ""), _to_number(r.get("DT"))) for r in rows),
        key=lambda p: p[0],
    )
    points = [(p, v) for p, v in points if p and v is not None]
    if not points:
        return None
    item = choice.item()
    unit = str(rows[0].get("UNIT_NM") or item.get("unit") or "")
    labels = choice.labels()
    focus = [name for _, name in labels if _norm(name) not in {_norm(n) for n in TOTAL_ITEM_NAMES}]
    subject = " ".join([*focus, item.get("name") or ""]).strip() or choice.table.tbl_nm
    series = [{"period": _fmt_period(p, period_type), "value": v} for p, v in points]

    last_p, last_v = series[-1]["period"], series[-1]["value"]
    growth_pct: float | None = None
    if len(series) >= 2 and series[-2]["value"]:
        growth_pct = round((last_v - series[-2]["value"]) / abs(series[-2]["value"]) * 100, 1)
    unit_txt = f" {unit}" if unit else ""
    quote = f"{last_p} {subject} {_fmt_number(last_v)}{unit_txt}"
    if growth_pct is not None:
        quote += f" (직전 기간 대비 {growth_pct:+.1f}%)"

    lines = [
        f"출처: {KOSIS_SOURCE_LABEL} · {choice.table.stat_nm or choice.table.tbl_nm}"
        + (f" ({choice.table.org_nm})" if choice.table.org_nm else ""),
        f"통계표: {choice.table.tbl_nm}",
        "분류: " + ", ".join(f"{k}={v}" for k, v in labels) if labels else "분류: 없음",
        f"항목: {item.get('name') or choice.item_id}" + (f" (단위: {unit})" if unit else ""),
        "기간별 수치:",
        *[f"- {s['period']}: {_fmt_number(s['value'])}{unit_txt}" for s in series],
    ]
    return RawSourceItem(
        project_id=project_id,
        section_code=SectionCode.MARKET.value,
        provider=KOSIS_PROVIDER,
        channel=KOSIS_CHANNEL,
        title=f"[{KOSIS_SOURCE_LABEL}] {choice.table.tbl_nm} — {subject}"[:480],
        content="\n".join(lines),
        source_url=choice.table.link_url or None,
        author=KOSIS_SOURCE_LABEL,
        published_at=utcnow_naive(),
        evidence_quote=quote,
        highlight_spans=[],
        sentiment="NEUTRAL",
        review_status="PENDING",
        metadata_json={
            "publisher": KOSIS_SOURCE_LABEL,
            "org_id": choice.table.org_id,
            "tbl_id": choice.table.tbl_id,
            "table_name": choice.table.tbl_nm,
            "stat_name": choice.table.stat_nm,
            "item_id": choice.item_id,
            "item_name": item.get("name"),
            "codes": choice.codes,
            "classification": [{"object": k, "value": v} for k, v in labels],
            "subject": subject,
            "unit": unit,
            "period_type": period_type,
            "series": series,
            "growth_pct": growth_pct,
            "selection_reason": choice.reason,
            "is_quote_verified": True,
        },
    )


async def collect_kosis_items(
    project: Project,
    *,
    kosis: Any,
    claude: Any | None,
    log: LogFn,
    current_year: int,
    force_refresh: bool = False,
) -> list[RawSourceItem]:
    """KOSIS 검색 → 표 메타 → 줄 선택 → 수치. 관련 통계가 없으면 빈 목록 (오류 아님)."""
    keywords = base_search_keywords(project)
    if claude is not None and claude.is_configured():
        try:
            res = await claude.complete_json(
                system_prompt="You map consumer products to official Korean statistics classification names. Return JSON only.",
                user_prompt=keyword_prompt(project),
                max_tokens=400,
            )
            for kw in res.get("keywords") or []:
                kw = str(kw).strip()
                if len(kw) >= 2 and kw not in keywords:
                    keywords.append(kw)
        except Exception as exc:  # 검색어 추천이 안 되면 기본 검색어로 계속한다
            logger.warning("KOSIS keyword suggestion failed: %s", exc)
            await log("검색어 추천 실패 · 기본 검색어로 진행")
    keywords = keywords[: MAX_SEARCH_KEYWORDS + 2]
    await log(f"통계표 검색어: {', '.join(keywords)}")

    results: dict[str, list[dict[str, Any]]] = {}
    for kw in keywords:
        rows = await kosis.search_tables(kw, force_refresh=force_refresh)
        results[kw] = rows
        await log(f"'{kw}' 검색 결과 {len(rows)}건")

    tables = rank_candidate_tables(results, current_year=current_year)
    if not tables:
        await log("최근까지 갱신되는 관련 통계표 없음")
        return []
    await log(f"후보 통계표 {len(tables)}개 항목 확인 중")
    for t in tables:
        apply_meta(t, await kosis.table_items(t.org_id, t.tbl_id, force_refresh=force_refresh))
    tables = [t for t in tables if t.items]

    choices: list[SeriesChoice] = []
    if claude is not None and claude.is_configured() and tables:
        try:
            res = await claude.complete_json(
                system_prompt="You select official statistics series that describe a product's domestic market. Return JSON only.",
                user_prompt=series_prompt(project, tables),
                max_tokens=1200,
            )
            for raw in res.get("series") or []:
                if isinstance(raw, dict):
                    c = validate_llm_choice(tables, raw)
                    if c:
                        choices.append(c)
        except Exception as exc:
            logger.warning("KOSIS series selection failed: %s", exc)
            await log("통계 줄 선택(AI) 실패 · 분류 이름 일치로 진행")
    if not choices:
        for t in tables:
            c = pick_series_by_keyword(t, keywords)
            if c:
                choices.append(c)
    choices = choices[:MAX_SERIES]
    if not choices:
        await log("제품과 맞는 통계 분류 없음")
        return []

    items: list[RawSourceItem] = []
    seen_series: set[tuple] = set()
    for c in choices:
        for period_type, count in PERIOD_ATTEMPTS:
            rows = await kosis.table_data(
                c.table.org_id,
                c.table.tbl_id,
                item_id=c.item_id,
                object_codes=c.object_codes(),
                period_type=period_type,
                latest_count=count,
                force_refresh=force_refresh,
            )
            item = build_source_item(project.id, c, rows, period_type) if rows else None
            if item:
                # 같은 조사의 다른 표가 같은 숫자를 주면 한 번만 쓴다 (분류별로 나눈 표의 '계'가 같음)
                fingerprint = (item.metadata_json["subject"], item.metadata_json["unit"], tuple((s["period"], s["value"]) for s in item.metadata_json["series"]))
                if fingerprint in seen_series:
                    await log(f"'{c.table.tbl_nm}' 앞의 통계와 같은 수치라 제외")
                    break
                seen_series.add(fingerprint)
                items.append(item)
                await log(f"'{c.table.tbl_nm}' {item.metadata_json['subject']} {len(rows)}개 기간 수신")
                break
        else:
            await log(f"'{c.table.tbl_nm}' 수치 없음")
    return items
