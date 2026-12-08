"""장표 글을 쉬운 말로 바꾼다.

팩트북은 마케팅 실무자가 아닌 사람도 읽는다. 바꿔 쓸 말이 있는 전문 용어·영어 약어·내부 도구명은
여기서 한 번에 쉬운 말로 바꾼다. 새로 생성하는 장표(AI 문장 포함)와 이미 만든 장표의 PPT 내보내기 모두에 적용된다.

- 바꾸지 않는 말(KEEP): 대체할 말이 없거나 이미 일상어인 것 — SNS, TOP, URL, PPT, MZ, vs,
  브랜드·제품명, 트렌드, 캠페인, 프리미엄, 라인업, 콜라보, 인플루언서, 크리에이터, 팝업
- 원문 인용(소비자 후기·SNS 게시물·근거 문장)은 바꾸지 않는다. 근거는 원문 그대로여야 하므로
  이 모듈은 '장표가 직접 쓰는 글'(제목·헤드카피·결론·표 머리글 등)에만 적용한다.
"""

from __future__ import annotations

import re

# (바꿀 말, 쉬운 말). 긴 표현을 먼저 둔다 — 'AS-IS → TO-BE' 가 'AS-IS' 보다 먼저 처리돼야 한다.
PLAIN_TERMS: tuple[tuple[str, str], ...] = (
    # 예전에 만든 장표의 파트 제목 (영어 괄호 통째로)
    ("Own Brand & Channels", "제품, 채널"),
    ("Market Size, Demand & Players", "규모, 수요, 주요 업체"),
    ("1:1 Deep Dive & 6-Axis Activity", "1:1 심층 비교, 마케팅 6분야"),
    ("VOC & Benchmarks", "소비자 반응, 참고 사례"),
    ("Summary & Appendix", "요약, 부록"),
    # 영어 제목·약어
    ("Executive Summary", "핵심 요약"),
    ("AS-IS → TO-BE", "현재 → 개선 방향"),
    ("AS-IS→TO-BE", "현재 → 개선 방향"),
    ("AS-IS->TO-BE", "현재 → 개선 방향"),
    ("As-Is → To-Be", "현재 → 개선 방향"),
    ("AS-IS", "현재"),
    ("TO-BE", "개선 방향"),
    ("As-Is", "현재"),
    ("To-Be", "개선 방향"),
    ("Owned SNS", "자사 공식 SNS"),
    ("Owned", "자사 채널"),
    ("Own Brand", "자사 브랜드"),
    ("Market Size", "시장 규모"),
    ("Deep Dive", "심층 비교"),
    ("Usage Scenario", "사용 상황"),
    ("Trade-off", "얻는 것과 잃는 것"),
    ("Benchmarks", "참고 사례"),
    ("Benchmark", "참고 사례"),
    ("Appendix", "부록"),
    ("INDEX", "목차"),
    ("CAGR", "연평균 성장률"),
    ("VOC", "소비자 반응"),
    ("USP", "차별점"),
    ("KBF", "구매 결정 요인"),
    ("KPI", "핵심 지표"),
    ("다중 API 수집 로그", "자료 수집 기록"),
    ("공개 API", "공개 자료"),
    ("카테고리 ID 매핑", "카테고리 번호 연결"),
    ("POS/매출", "매장 판매, 매출"),
    ("사전 QC", "사전 품질 점검"),
    ("QC", "품질 점검"),
    ("SoS", "검색 점유율"),
    ("SOV", "언급 점유율"),
    ("UGC", "소비자 게시물"),
    ("ER", "반응률"),
    ("News/PR", "뉴스, 홍보"),
    ("PR", "홍보"),
    ("IG", "인스타그램"),
    # 내부 도구·코드 이름 (보고서 독자는 알 필요가 없음)
    ("PressMetricsService 정량 집계", "보도 건수 집계"),
    ("PressMetricsService", "보도 건수 집계"),
    ("PressMetrics", "보도 건수 집계"),
    ("ScrapeCreators", "SNS 공개 데이터"),
    ("Apify ", ""),
    ("Perplexity 리서치", "웹 리서치"),
    ("Perplexity", "AI 웹 검색"),
    ("(week)", "(주 단위)"),
    ("(month)", "(월 단위)"),
    ("(date)", "(일 단위)"),
    # 우리말로 바꿀 수 있는 외래어·업계 용어
    ("트레이드오프", "얻는 것과 잃는 것"),
    ("디커플링", "따로 움직임"),
    ("포지셔닝 맵", "시장 위치 지도"),
    ("2x2 포지셔닝", "2x2 위치 비교"),
    ("포지셔닝", "시장 내 위치"),
    ("핵심 인사이트", "핵심 발견"),
    ("인사이트", "발견한 점"),
    ("전략적 시사점", "의미와 할 일"),
    ("시사점", "의미"),
    ("벤치마크", "참고 사례"),
    ("플레이어", "업체"),
    ("딥리서치", "심층 조사"),
    ("티징", "예고"),
    ("레퍼런스", "참고 사례"),
    ("바이럴", "입소문"),
    ("시딩", "제품 협찬"),
    ("모멘텀", "상승세"),
    ("타깃 고객", "주요 고객"),
    ("핵심 타깃", "핵심 고객"),
    ("타깃층", "주요 고객층"),
    ("타겟", "주요 고객"),
    ("타깃", "주요 고객"),
    ("소구점", "강조점"),
    ("소구", "강조"),
    ("오가닉", "자연 발생"),
    ("제품 포트폴리오", "제품 구성"),
    ("포트폴리오", "제품 구성"),
    ("유료 부스팅", "유료 광고"),
    ("부스팅", "광고 노출"),
    ("포지션", "위치"),
    ("편중", "쏠림"),
    ("정량", "수치"),
    ("정성", "내용"),
    ("감성 분포", "긍정, 부정 분포"),
    ("감성 비율", "긍정, 부정 비율"),
    ("감성 분류", "긍정, 부정 분류"),
)

# 쉬운 말이 앞에 이미 있는 괄호 속 약어 — '검색 점유율(SoS)' 는 '검색 점유율' 로
_PAREN_ACRONYM_RE = re.compile(r"\s?\((?:SoS|SOV|ER|VOC|USP|KBF|KPI|CAGR|UGC|PR|Trade-off|Usage Scenario|AS-IS|TO-BE)\)")

_ASCII_TERM = re.compile(r"^[A-Za-z][A-Za-z\- &>→]*$")
_URL_RE = re.compile(r"https?://\S+")
_MIDDLE_DOT_RE = re.compile(r"[\u00b7\u318d\u2027\u30fb]")
_SCORE_GRADE_DOT_RE = re.compile(r"(\d+점)\s*[\u00b7\u318d\u2027\u30fb]+\s*([가-힣]+)")
_PART_DOT_RE = re.compile(r"(PART\s*\d+|표지)\s*[\u00b7\u318d\u2027\u30fb]+\s*")


def strip_middle_dots(text: str | None) -> str:
    """장표 문구의 가운뎃점(·, ㆍ, ‧, ・)을 자연스러운 한국어 구분(쉼표·괄호·대시)으로 바꾼다. URL 은 유지."""
    if not text:
        return text or ""
    s = str(text)
    if not _MIDDLE_DOT_RE.search(s):
        return s
    urls: dict[str, str] = {}

    def _mask(m: re.Match[str]) -> str:
        key = f"\x00MD{len(urls)}\x00"
        urls[key] = m.group(0)
        return key

    s = _URL_RE.sub(_mask, s)
    s = _SCORE_GRADE_DOT_RE.sub(r"\1 (\2)", s)
    s = _PART_DOT_RE.sub(r"\1 — ", s)
    s = re.sub(r"^\s*[\u00b7\u318d\u2027\u30fb]+\s*|\s*[\u00b7\u318d\u2027\u30fb]+\s*$", "", s)
    s = re.sub(r"\s*[\u00b7\u318d\u2027\u30fb]+\s*", ", ", s)
    s = re.sub(r",\s*,+", ", ", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    for key, url in urls.items():
        s = s.replace(key, url)
    return s


def find_middle_dots(text: str | None) -> list[str]:
    """URL 을 제외하고 남아 있는 가운뎃점 목록 (검사·테스트용)."""
    if not text:
        return []
    s = _URL_RE.sub(" ", str(text))
    return _MIDDLE_DOT_RE.findall(s)

# 받침에 따라 바뀌는 조사: (받침 없음, 받침 있음)
_PARTICLES = (("는", "은"), ("가", "이"), ("를", "을"), ("와", "과"), ("로", "으로"))


def _has_batchim(ch: str) -> bool | None:
    code = ord(ch) - 0xAC00
    if not 0 <= code <= 11171:
        return None
    return code % 28 != 0


def _rieul_final(ch: str) -> bool:
    code = ord(ch) - 0xAC00
    return 0 <= code <= 11171 and code % 28 == 8


# 바꾼 말에 바로 붙은 조사 (뒤에 한글이 더 이어지면 조사가 아니라 다른 낱말로 보고 건드리지 않는다)
_PARTICLE_TAIL = r"(?P<particle>으로|로|은|는|이|가|을|를|과|와)?(?![가-힣])"


def _compile(term: str) -> re.Pattern[str]:
    escaped = re.escape(term)
    if _ASCII_TERM.match(term.strip()):
        # 영어 약어는 다른 영어 단어의 일부일 때 바꾸지 않는다 ('PR' ↔ 'PRO', 'ER' ↔ 'RED')
        return re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])(?:{_PARTICLE_TAIL})?")
    return re.compile(rf"{escaped}(?:{_PARTICLE_TAIL})?")


_COMPILED = tuple((_compile(old), new) for old, new in PLAIN_TERMS)


def _particle_for(replacement: str, particle: str) -> str:
    """바꾼 말의 받침에 맞게 조사를 고른다 ('USP는' → '차별점은')."""
    last = replacement.rstrip()[-1:]
    batchim = _has_batchim(last) if last else None
    if batchim is None:
        return particle
    for plain, with_batchim in _PARTICLES:
        if particle in (plain, with_batchim):
            if plain == "로":
                return "로" if (not batchim or _rieul_final(last)) else "으로"
            return with_batchim if batchim else plain
    return particle


def _replace_one(text: str, pattern: re.Pattern[str], new: str) -> str:
    def _sub(m: re.Match[str]) -> str:
        particle = m.group("particle") or ""
        return new + (_particle_for(new, particle) if particle else "")

    return pattern.sub(_sub, text)


def to_plain_korean(text: str | None) -> str:
    """장표가 직접 쓰는 글의 전문 용어를 쉬운 말로 바꾼다. URL 은 건드리지 않는다."""
    if not text:
        return text or ""
    s = str(text)
    urls: dict[str, str] = {}

    def _mask(m: re.Match[str]) -> str:
        key = f"\x00{len(urls)}\x00"
        urls[key] = m.group(0)
        return key

    s = _URL_RE.sub(_mask, s)
    s = _PAREN_ACRONYM_RE.sub("", s)
    for pattern, new in _COMPILED:
        if pattern.search(s):
            s = _replace_one(s, pattern, new)
    s = strip_middle_dots(s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    for key, url in urls.items():
        s = s.replace(key, url)
    return s


def find_jargon(text: str | None) -> list[str]:
    """남아 있는 바꿀 수 있는 전문 용어 목록 (검사·테스트용)."""
    if not text:
        return []
    s = _URL_RE.sub(" ", str(text))
    return [old for (old, _), (pattern, _) in zip(PLAIN_TERMS, _COMPILED) if pattern.search(s)]


# ── 장표 단위 적용 ────────────────────────────────────────────────────────────
# 원문을 그대로 보여주는 시각 자료(SNS 게시물 카드, 소비자 반응 원문 목록)는 바꾸지 않는다
RAW_CONTENT_ASSET_TYPES = {"SNS_TOP5_CARD", "EVIDENCE_INDEX"}
# 시각 자료 metadata 중 장표가 직접 쓰는 설명 글만 바꾼다 (인용·게시물 본문·브랜드 해시태그는 제외)
AUTHORED_METADATA_KEYS = {
    "reading_guide",
    "diagnostic_summary",
    "account_archetype",
    "headline_hint",
    "format_gap_diagnosis",
    "execution_points",
    "hero_metric_label",
    "axis",
    "insight",
    "insights",
    "summary",
    "subtitle",
    "macro_label",
    "campaign_name",
    "target_channel",
    "area",
}


def _plain_cell(cell: object) -> object:
    if not isinstance(cell, str):
        return cell
    t = cell.strip()
    # URL·출처 태그가 붙은 인용('[네이버 블로그] …')·따옴표 인용은 원문이므로 그대로 둔다
    if t.startswith(("http://", "https://", "[", "'", '"', "“", "‘")):
        return cell
    return to_plain_korean(cell)


def _plain_meta(value: object, key: str | None = None) -> object:
    if isinstance(value, dict):
        return {k: _plain_meta(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain_meta(v, key) for v in value]
    if isinstance(value, str) and key in AUTHORED_METADATA_KEYS:
        return to_plain_korean(value)
    return value


def plain_visual_assets(assets: list | None) -> list | None:
    if not assets:
        return assets
    out = []
    for a in assets:
        if not isinstance(a, dict) or a.get("asset_type") in RAW_CONTENT_ASSET_TYPES:
            out.append(a)
            continue
        b = dict(a)
        for k in ("title", "caption"):
            if isinstance(b.get(k), str):
                b[k] = to_plain_korean(b[k])
        if isinstance(b.get("metadata"), dict):
            b["metadata"] = _plain_meta(b["metadata"])
        out.append(b)
    return out


def plain_slide_fields(slide: object) -> dict[str, object]:
    """장표의 '직접 쓴 글'을 쉬운 말로 바꾼 새 값들을 돌려준다 (입력 객체는 바꾸지 않음).

    근거 인용(bullets.evidence_quote)·숫자 값(kpi value)·부록 출처 목록은 원문 그대로 둔다.
    """
    g = lambda name: getattr(slide, name, None)  # noqa: E731
    out: dict[str, object] = {
        "title": to_plain_korean(g("title")) if g("title") else g("title"),
        "headcopy": to_plain_korean(g("headcopy")) if g("headcopy") else g("headcopy"),
        "footnote": to_plain_korean(g("footnote")) if g("footnote") else g("footnote"),
    }
    bullets = g("bullets_json")
    out["bullets_json"] = (
        [
            {**b, "claim": to_plain_korean(b.get("claim")), "source_name": to_plain_korean(b.get("source_name")) or b.get("source_name")}
            if isinstance(b, dict)
            else b
            for b in bullets
        ]
        if bullets
        else bullets
    )
    kpis = g("kpi_cards_json")
    out["kpi_cards_json"] = (
        [
            {
                **k,
                **{f: to_plain_korean(k.get(f)) for f in ("label", "delta", "basis") if isinstance(k.get(f), str)},
            }
            if isinstance(k, dict)
            else k
            for k in kpis
        ]
        if kpis
        else kpis
    )
    table = g("table_json")
    if isinstance(table, dict):
        is_appendix = g("slide_type") == "APPENDIX_SOURCES"
        out["table_json"] = {
            **table,
            "headers": [_plain_cell(h) for h in (table.get("headers") or [])],
            "rows": [
                [strip_middle_dots(c) if isinstance(c, str) else c for c in row]
                if isinstance(row, list)
                else row
                for row in (table.get("rows") or [])
            ]
            if is_appendix
            else [[_plain_cell(c) for c in row] if isinstance(row, list) else row for row in (table.get("rows") or [])],
        }
    else:
        out["table_json"] = table
    a2b = g("as_is_to_be_json")
    out["as_is_to_be_json"] = (
        {
            **a2b,
            **{
                f: [to_plain_korean(x) if isinstance(x, str) else x for x in (a2b.get(f) or [])]
                for f in ("as_is_points", "key_issues", "to_be_directions")
            },
        }
        if isinstance(a2b, dict)
        else a2b
    )
    out["visual_assets_json"] = plain_visual_assets(g("visual_assets_json"))
    return out


def apply_plain_language(slide: object) -> object:
    """장표 객체에 쉬운 말을 바로 적용한다 (생성 중인 장표·내보내기용 복사본에 사용)."""
    for field, value in plain_slide_fields(slide).items():
        setattr(slide, field, value)
    return slide
