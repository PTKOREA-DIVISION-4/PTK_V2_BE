"""Pure-Pillow 2x-supersampled crisp PNG renderer for Division 4 channel brand symbols."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

CHANNEL_SPECS: dict[str, dict[str, str]] = {
    "instagram": {"label": "Instagram", "bg": "#E1306C", "fg": "#FFFFFF", "glyph": "IG"},
    "youtube": {"label": "YouTube", "bg": "#DC2626", "fg": "#FFFFFF", "glyph": "PLAY"},
    "naver_blog": {"label": "네이버 블로그", "bg": "#03C75A", "fg": "#FFFFFF", "glyph": "B"},
    "naver_cafe": {"label": "네이버 카페", "bg": "#029E47", "fg": "#FFFFFF", "glyph": "C"},
    "naver_datalab": {"label": "네이버 데이터랩", "bg": "#03C75A", "fg": "#FFFFFF", "glyph": "N"},
    "dcinside": {"label": "디시인사이드", "bg": "#1D4ED8", "fg": "#FFFFFF", "glyph": "DC"},
    "fmkorea": {"label": "에펨코리아", "bg": "#2563EB", "fg": "#FFFFFF", "glyph": "FM"},
    "theqoo": {"label": "더쿠", "bg": "#7C3AED", "fg": "#FFFFFF", "glyph": "Q"},
    "clien": {"label": "클리앙", "bg": "#0F766E", "fg": "#FFFFFF", "glyph": "CL"},
    "news_press": {"label": "뉴스·홍보", "bg": "#111111", "fg": "#FFFFFF", "glyph": "NEWS"},
    "perplexity_research": {"label": "웹 리서치", "bg": "#0E7490", "fg": "#FFFFFF", "glyph": "AI"},
    "naver_kin": {"label": "네이버 지식iN", "bg": "#03C75A", "fg": "#FFFFFF", "glyph": "iN"},
    "web_blog": {"label": "블로그", "bg": "#F59E0B", "fg": "#FFFFFF", "glyph": "B"},
    "web_community": {"label": "해외·SNS 커뮤니티", "bg": "#475569", "fg": "#FFFFFF", "glyph": "COM"},
    "web_document": {"label": "웹 문서", "bg": "#64748B", "fg": "#FFFFFF", "glyph": "WEB"},
    "official": {"label": "공식", "bg": "#E9501F", "fg": "#FFFFFF", "glyph": "OFF"},
}


def normalize_channel_key(raw: str | None) -> str:
    """채널 키·한글 채널 이름 → 아이콘 키. 모르는 값은 '웹 문서' (공식 채널로 가정하지 않는다)."""
    val = (raw or "").strip().lower()
    if "kosis" in val or "통계청" in val:
        return "kosis_stats"
    if "insta" in val or val == "ig" or "인스타" in val:
        return "instagram"
    if "youtube" in val or val == "yt" or "shorts" in val or "유튜브" in val or "쇼츠" in val:
        return "youtube"
    if "naver_kin" in val or "지식in" in val or "kin.naver" in val:
        return "naver_kin"
    if "naver_blog" in val or "네이버 블로그" in val or "blog.naver" in val:
        return "naver_blog"
    if "blog" in val or "블로그" in val or "tistory" in val or "brunch" in val or "velog" in val:
        return "web_blog"
    if "cafe" in val or "카페" in val:
        return "naver_cafe"
    if "datalab" in val or "데이터랩" in val or "naver" in val:
        return "naver_datalab"
    if "dcinside" in val or "디시" in val:
        return "dcinside"
    if "fmkorea" in val or "에펨" in val:
        return "fmkorea"
    if "theqoo" in val or "더쿠" in val:
        return "theqoo"
    if "clien" in val or "클리앙" in val:
        return "clien"
    if "news" in val or "press" in val or "언론" in val or "보도" in val:
        return "news_press"
    if "perplexity" in val or "research" in val or "리서치" in val:
        return "perplexity_research"
    if "web_community" in val or "커뮤니티" in val or "reddit" in val or "facebook" in val:
        return "web_community"
    if "official" in val or "공식" in val:
        return "official"
    return "web_document"


@lru_cache(maxsize=8)
def _load_font(size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path.home() / "Library" / "Fonts" / "Pretendard-Bold.ttf",
        Path("/Library/Fonts/Pretendard-Bold.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size_px)
            except Exception:
                continue
    return ImageFont.load_default()


ASSET_ICON_DIR = Path(__file__).resolve().parent / "assets" / "channel_icons"


def render_channel_icon(channel_key: str, output_dir: Path, size_px: int = 64) -> Path:
    """Loads authentic service icon PNG if bundled, or renders a 2x-supersampled Pillow badge fallback."""
    norm = normalize_channel_key(channel_key)
    spec = CHANNEL_SPECS.get(norm, CHANNEL_SPECS["official"])
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"icon_{norm}_{size_px}.png"
    if out_path.exists():
        return out_path

    bundled = ASSET_ICON_DIR / f"{norm}.png"
    if bundled.exists():
        try:
            with Image.open(bundled) as raw_im:
                icon = raw_im.convert("RGBA").resize((size_px, size_px), Image.Resampling.LANCZOS)
                mask = Image.new("L", (size_px, size_px), 0)
                mask_draw = ImageDraw.Draw(mask)
                mask_draw.rounded_rectangle(
                    [(0, 0), (size_px - 1, size_px - 1)],
                    radius=max(4, int(size_px * 0.2)),
                    fill=255,
                )
                rounded = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
                rounded.paste(icon, (0, 0), mask)
                rounded.save(out_path, format="PNG")
                return out_path
        except Exception:
            pass

    hi = size_px * 2
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    radius = int(hi * 0.24)
    draw.rounded_rectangle([(0, 0), (hi - 1, hi - 1)], radius=radius, fill=spec["bg"])

    glyph = spec["glyph"]
    if norm == "youtube":
        # White rounded play triangle centered
        cx, cy = hi // 2, hi // 2
        r = int(hi * 0.26)
        pts = [(cx - int(r * 0.55), cy - r), (cx + r, cy), (cx - int(r * 0.55), cy + r)]
        draw.polygon(pts, fill=spec["fg"])
    elif norm == "instagram":
        # Stylized camera frame + lens circle
        pad = int(hi * 0.22)
        draw.rounded_rectangle(
            [(pad, pad), (hi - pad, hi - pad)],
            radius=int(hi * 0.16),
            outline=spec["fg"],
            width=max(3, hi // 16),
        )
        r_in = int(hi * 0.15)
        draw.ellipse(
            [(hi // 2 - r_in, hi // 2 - r_in), (hi // 2 + r_in, hi // 2 + r_in)],
            outline=spec["fg"],
            width=max(3, hi // 16),
        )
        dot_r = max(2, hi // 24)
        dx, dy = int(hi * 0.68), int(hi * 0.32)
        draw.ellipse([(dx - dot_r, dy - dot_r), (dx + dot_r, dy + dot_r)], fill=spec["fg"])
    else:
        font_sz = int(hi * (0.28 if len(glyph) >= 4 else 0.42))
        font = _load_font(font_sz)
        bbox = draw.textbbox((0, 0), glyph, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = (hi - tw) / 2 - bbox[0]
        ty = (hi - th) / 2 - bbox[1]
        draw.text((tx, ty), glyph, font=font, fill=spec["fg"])

    final = img.resize((size_px, size_px), Image.Resampling.LANCZOS)
    final.save(out_path, format="PNG")
    return out_path


# 통계청 KOSIS 공식 통계 (시장 환경 보조 근거)
CHANNEL_SPECS["kosis_stats"] = {"label": "통계청 KOSIS", "bg": "#1E3A8A", "fg": "#FFFFFF", "glyph": "KS"}
