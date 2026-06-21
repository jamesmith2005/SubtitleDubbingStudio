#!/usr/bin/env python
"""Phase 2 translation pipeline: source subtitle -> Vietnamese subtitle + voice text."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


def log_progress(message: str) -> None:
    """Emit a single-line progress message on stderr so the Tauri host can stream it to the UI."""
    try:
        print(f"[PHASE2] {message}", file=sys.stderr, flush=True)
    except Exception:
        pass


DEFAULT_GENRES: dict[str, dict[str, Any]] = {
    "modern_crime": {
        "label": "Phim phá án hiện đại",
        "system": "Dịch như biên tập viên phụ đề phim phá án hiện đại. Ưu tiên rõ manh mối, quan hệ điều tra, lời khai, thuật ngữ cảnh sát và pháp y tự nhiên trong tiếng Việt.",
        "style": "ngắn, căng, rõ logic, không văn hoa quá mức",
    },
    "modern_romance": {
        "label": "Ngôn tình hiện đại",
        "system": "Dịch như phụ đề phim ngôn tình hiện đại. Giữ cảm xúc, sắc thái thân mật, xưng hô tự nhiên, tránh dịch cứng từng chữ.",
        "style": "mềm, đời thường, giàu cảm xúc nhưng không sến quá",
    },
    "palace_intrigue": {
        "label": "Cung đấu cổ trang",
        "system": "Dịch như phụ đề phim cung đấu cổ trang. Giữ lễ nghi, chức vị, thứ bậc, sắc thái mưu mô và xưng hô cổ trang Việt hóa tự nhiên.",
        "style": "trang trọng vừa phải, cổ phong dễ hiểu",
    },
    "xianxia": {
        "label": "Tiên hiệp / huyền huyễn",
        "system": "Dịch như truyện/phim tiên hiệp. Giữ nhất quán cảnh giới, công pháp, pháp bảo, tông môn, đạo hữu, sư huynh/sư muội và tên riêng.",
        "style": "hào sảng, rõ thuật ngữ, không hiện đại hóa quá tay",
    },
    "wuxia": {
        "label": "Kiếm hiệp / võ hiệp",
        "system": "Dịch như phụ đề kiếm hiệp. Giữ khí chất giang hồ, môn phái, chiêu thức, ân oán và xưng hô võ lâm tự nhiên.",
        "style": "gọn, có khí phách, không lạm dụng Hán Việt khó hiểu",
    },
    "sci_fi": {
        "label": "Khoa học viễn tưởng",
        "system": "Dịch như phụ đề khoa học viễn tưởng. Thuật ngữ công nghệ, không gian, AI, sinh học và vật lý phải nhất quán, dễ hiểu.",
        "style": "rõ ràng, hiện đại, chính xác thuật ngữ",
    },
    "documentary": {
        "label": "Phim tài liệu",
        "system": "Dịch như thuyết minh phim tài liệu. Ưu tiên độ chính xác, ngữ điệu trung lập, thuật ngữ chuẩn và câu tiếng Việt mạch lạc.",
        "style": "trang nhã, chính xác, ít cảm thán",
    },
    "film_review": {
        "label": "Review phim",
        "system": "Dịch như kịch bản review phim cho khán giả Việt. Câu kể phải gọn, cuốn, dễ đọc voice, giữ đủ tình tiết chính.",
        "style": "nhanh, rõ, có nhịp kể, không lan man",
    },
    "technical": {
        "label": "Kỹ thuật / công nghệ",
        "system": "Dịch như tài liệu kỹ thuật. Thuật ngữ phải chuẩn, nhất quán, ưu tiên chính xác hơn văn hoa.",
        "style": "ngắn, chính xác, thực dụng",
    },
    "douyin_short": {
        "label": "Douyin / video ngắn",
        "system": "Dịch như phụ đề video ngắn Douyin/TikTok. Câu phải cực gọn, tự nhiên với người Việt, giữ hook và nhịp nhanh.",
        "style": "ngắn, bắt tai, rõ ý, không dài dòng",
    },
}

STYLE_RULES = {
    "balanced": "Cân bằng giữa sát nghĩa và tự nhiên.",
    "literal": "Sát nghĩa hơn, không tự ý diễn giải.",
    "natural": "Tự nhiên như người Việt nói, vẫn giữ đủ ý.",
    "voice_short": "Rút gọn cho TTS, ưu tiên nhịp đọc mượt và đủ ý chính.",
}

MOCK_TRANSLATIONS = {
    "这个方法真的非常简单": "Phương pháp này thật sự rất đơn giản",
    "我们现在开始测试": "Bây giờ chúng ta bắt đầu kiểm tra",
    "你好": "Xin chào",
    "谢谢": "Cảm ơn",
}

POLLINATIONS_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)


def json_dump(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).replace("\ufeff", "").strip())


def build_api_headers(api_key: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": POLLINATIONS_BROWSER_USER_AGENT,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    token = clean_text(api_key)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def srt_ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms_total = int(round(seconds * 1000))
    hh = ms_total // 3_600_000
    ms_total %= 3_600_000
    mm = ms_total // 60_000
    ms_total %= 60_000
    ss = ms_total // 1000
    ms = ms_total % 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def write_srt(path: Path, segments: list[dict[str, Any]], field: str) -> None:
    lines: list[str] = []
    for idx, item in enumerate(segments, start=1):
        text = clean_text(item.get(field, ""))
        if not text:
            continue
        lines.append(str(idx))
        lines.append(f"{srt_ts(float(item['start']))} --> {srt_ts(float(item['end']))}")
        lines.append(text)
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).strip() + ("\n" if lines else ""), encoding="utf-8")


def write_txt(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(clean_text(line) for line in lines if clean_text(line)), encoding="utf-8")


def load_genres() -> dict[str, dict[str, Any]]:
    templates_path = Path(__file__).parent / "templates" / "genre_templates.json"
    if not templates_path.exists():
        return DEFAULT_GENRES
    try:
        loaded = json.loads(templates_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return {**DEFAULT_GENRES, **loaded}
    except Exception:
        return DEFAULT_GENRES
    return DEFAULT_GENRES


def load_source_segments(project_dir: Path) -> list[dict[str, Any]]:
    source_path = project_dir / "subtitles" / "zh_fused.json"
    if not source_path.exists():
        raise FileNotFoundError(f"Cannot find source subtitle JSON: {source_path}")
    raw = json.loads(source_path.read_text(encoding="utf-8"))
    segments = raw.get("segments", [])
    if not isinstance(segments, list) or not segments:
        raise ValueError("Source subtitle is empty. Run phase 1 first.")

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(segments, start=1):
        text = clean_text(item.get("text", ""))
        if not text:
            continue
        normalized.append(
            {
                "id": int(item.get("id") or idx),
                "start": round(float(item.get("start", 0)), 3),
                "end": round(float(item.get("end", 0)), 3),
                "source_text": text,
                "source": item.get("source", "source"),
            }
        )
    if not normalized:
        raise ValueError("Source subtitle has no usable text.")
    return normalized


def chunk_segments(segments: list[dict[str, Any]], chunk_size: int = 30) -> list[list[dict[str, Any]]]:
    return [segments[i : i + chunk_size] for i in range(0, len(segments), chunk_size)]


def mock_translate_text(text: str, genre: str, style: str) -> str:
    text = clean_text(text)
    if text in MOCK_TRANSLATIONS:
        return MOCK_TRANSLATIONS[text]
    if re.search(r"[\u4e00-\u9fff]", text):
        return f"Bản dịch thử: {text}"
    return text


def make_voice_text(text: str, duration: float, style: str) -> str:
    text = clean_text(text)
    if style != "voice_short":
        return text
    max_chars = max(18, int(duration * 12))
    if len(text) <= max_chars:
        return text
    trimmed = text[:max_chars].rsplit(" ", 1)[0].strip()
    return trimmed or text[:max_chars].strip()


def translate_mock(chunk: list[dict[str, Any]], genre: str, style: str) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in chunk:
        duration = max(0.1, float(item["end"]) - float(item["start"]))
        vi_subtitle = mock_translate_text(item["source_text"], genre, style)
        output.append(
            {
                "id": item["id"],
                "vi_subtitle": vi_subtitle,
                "vi_voice_text": make_voice_text(vi_subtitle, duration, style),
                "confidence": 0.45,
                "notes": ["mock_provider_for_flow_test"],
            }
        )
    return output


def build_system_prompt(genre_data: dict[str, Any], style: str, create_voice_text: bool) -> str:
    return "\n".join(
        [
            genre_data.get("system", DEFAULT_GENRES["film_review"]["system"]),
            f"Văn phong: {STYLE_RULES.get(style, STYLE_RULES['balanced'])}",
            "Yêu cầu chung: dịch sang tiếng Việt đúng, đủ ý, tự nhiên; không bịa thêm; giữ nhất quán tên riêng, địa danh, chức vị và thuật ngữ.",
            "Phụ đề Việt phải ngắn gọn, không dài quá mức so với thời lượng hiển thị.",
            "Nếu gặp tên riêng chưa chắc, giữ nguyên hoặc phiên âm nhất quán, không đổi lung tung giữa các dòng.",
            "Trả về JSON hợp lệ duy nhất, không markdown.",
            'Schema bắt buộc: {"segments":[{"id":1,"vi_subtitle":"...","vi_voice_text":"...","confidence":0.9,"notes":[]}]}',
            "vi_voice_text phải ngắn hơn hoặc bằng vi_subtitle khi cần đọc TTS." if create_voice_text else "vi_voice_text có thể giống vi_subtitle.",
        ]
    )


def call_openai_compatible(chunk: list[dict[str, Any]], options: dict[str, Any], genre_data: dict[str, Any]) -> list[dict[str, Any]]:
    provider = str(options.get("provider", "openai_compatible"))
    if provider == "pollinations":
        # Pollinations endpoint is fixed. Only accept overrides from UI/env when they actually point at pollinations,
        # otherwise we'd send requests to the wrong host (e.g. the default OpenAI URL left in the UI state).
        candidate_endpoint = clean_text(options.get("endpoint") or "")
        env_endpoint = clean_text(os.environ.get("POLLINATIONS_ENDPOINT") or "")
        default_endpoint = "https://gen.pollinations.ai/v1/chat/completions"
        if candidate_endpoint and "pollinations.ai" in candidate_endpoint.lower():
            endpoint = candidate_endpoint
        elif env_endpoint and "pollinations.ai" in env_endpoint.lower():
            endpoint = env_endpoint
        else:
            endpoint = default_endpoint
            if candidate_endpoint and candidate_endpoint != default_endpoint:
                log_progress(
                    f"Ignoring non-Pollinations endpoint from options ({candidate_endpoint}); using {default_endpoint}"
                )
        api_key = clean_text(options.get("api_key") or os.environ.get("POLLINATIONS_KEY") or os.environ.get("SUBTITLE_STUDIO_POLLINATIONS_KEY") or "")
        # Pollinations exposes GPT-5 family via OpenAI-compatible aliases. openai-fast = gpt-5-nano (verified via /v1/models).
        model = clean_text(options.get("model")) or "openai-fast"
    else:
        endpoint = clean_text(options.get("endpoint") or os.environ.get("SUBTITLE_STUDIO_TRANSLATE_ENDPOINT") or "https://api.openai.com/v1/chat/completions")
        api_key = clean_text(options.get("api_key") or os.environ.get("SUBTITLE_STUDIO_TRANSLATE_API_KEY") or os.environ.get("OPENAI_API_KEY") or "")
        model = clean_text(options.get("model") or os.environ.get("SUBTITLE_STUDIO_TRANSLATE_MODEL") or "gpt-4o-mini")
    if provider != "pollinations" and not api_key:
        raise RuntimeError("Translation API key is required for this provider.")

    payload_segments = [
        {
            "id": item["id"],
            "start": item["start"],
            "end": item["end"],
            "source_text": item["source_text"],
        }
        for item in chunk
    ]
    user_prompt = json.dumps(
        {
            "task": "Translate source subtitles to Vietnamese.",
            "genre": options.get("genre"),
            "style": options.get("style"),
            "segments": payload_segments,
        },
        ensure_ascii=False,
    )
    body = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": build_system_prompt(genre_data, str(options.get("style", "balanced")), bool(options.get("create_voice_text", True)))},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},
    }
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=build_api_headers(api_key),
        method="POST",
    )
    chunk_ids = [item["id"] for item in chunk]
    chunk_label = f"#{chunk_ids[0]}-#{chunk_ids[-1]}" if chunk_ids else "(empty)"
    log_progress(f"-> POST {endpoint} (model={model}, segments={len(chunk)}, ids={chunk_label})")
    request_started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=int(options.get("timeout", 120))) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        log_progress(f"!! HTTP {exc.code} {detail[:200]}")
        raise RuntimeError(f"Translation API failed: HTTP {exc.code} {detail[:500]} (endpoint={endpoint}, model={model})") from exc
    except urllib.error.URLError as exc:
        log_progress(f"!! Connection error: {exc.reason}")
        raise RuntimeError(f"Translation API connection failed: {exc.reason} (endpoint={endpoint})") from exc
    log_progress(f"<- 200 OK in {time.perf_counter() - request_started:.2f}s ({len(raw)} bytes)")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Translation API returned non-JSON response: {raw[:500]}") from exc
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Translation API response missing choices/message: {raw[:500]}") from exc
    content_stripped = content.strip()
    if content_stripped.startswith("```"):
        content_stripped = content_stripped.strip("`")
        if content_stripped.lower().startswith("json"):
            content_stripped = content_stripped[4:]
        content_stripped = content_stripped.strip()
    try:
        parsed = json.loads(content_stripped)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Translation API content is not valid JSON: {content_stripped[:500]}") from exc
    segments = parsed.get("segments", parsed if isinstance(parsed, list) else [])
    if not isinstance(segments, list):
        raise RuntimeError("Translation API returned JSON without a segments array.")
    return segments


def normalize_translated(
    source_segments: list[dict[str, Any]],
    translated_items: list[dict[str, Any]],
    style: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_id = {int(item.get("id")): item for item in translated_items if item.get("id") is not None}
    output: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    for source in source_segments:
        item = by_id.get(int(source["id"]))
        if not item:
            item = {
                "id": source["id"],
                "vi_subtitle": "",
                "vi_voice_text": "",
                "confidence": 0,
                "notes": ["missing_translation"],
            }
            flags.append({"severity": "error", "code": "missing_translation", "segment_id": source["id"]})
        duration = max(0.1, float(source["end"]) - float(source["start"]))
        vi_subtitle = clean_text(item.get("vi_subtitle", ""))
        vi_voice_text = clean_text(item.get("vi_voice_text") or vi_subtitle)
        if style == "voice_short":
            vi_voice_text = make_voice_text(vi_voice_text, duration, style)
        if not vi_subtitle:
            flags.append({"severity": "error", "code": "empty_vi_subtitle", "segment_id": source["id"]})
        if len(vi_subtitle) / duration > 18:
            flags.append({"severity": "warn", "code": "long_vi_subtitle", "segment_id": source["id"]})
        if vi_voice_text and len(vi_voice_text) / duration > 14:
            flags.append({"severity": "warn", "code": "long_vi_voice_text", "segment_id": source["id"]})
        output.append(
            {
                "id": source["id"],
                "start": source["start"],
                "end": source["end"],
                "source_text": source["source_text"],
                "vi_subtitle": vi_subtitle,
                "vi_voice_text": vi_voice_text,
                "text": vi_subtitle,
                "source": "vi_translation",
                "confidence": float(item.get("confidence", 0.8) or 0.8),
                "needs_review": bool(item.get("needs_review", False)),
                "notes": item.get("notes", []),
            }
        )
    return output, flags


def translate_project(project_dir: Path, options: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    subtitles_dir = project_dir / "subtitles"
    logs_dir = project_dir / "logs"
    source_segments = load_source_segments(project_dir)
    genres = load_genres()
    genre = str(options.get("genre", "film_review"))
    genre_data = genres.get(genre, genres["film_review"])
    provider = str(options.get("provider", "mock"))
    style = str(options.get("style", "balanced"))
    chunk_size = max(5, min(60, int(options.get("chunk_size", 30))))
    translated_raw: list[dict[str, Any]] = []
    provider_errors: list[str] = []

    log_progress(
        f"Start translation: provider={provider} genre={genre} style={style} "
        f"segments={len(source_segments)} chunk_size={chunk_size}"
    )
    if provider in {"openai_compatible", "pollinations"}:
        model_hint = clean_text(options.get("model")) or ("openai-fast" if provider == "pollinations" else "gpt-4o-mini")
        log_progress(f"Using model: {model_hint}")

    chunks = list(chunk_segments(source_segments, chunk_size=chunk_size))
    total_chunks = len(chunks)
    for chunk_index, chunk in enumerate(chunks, start=1):
        log_progress(f"Chunk {chunk_index}/{total_chunks} ({len(chunk)} segments)")
        if provider == "mock":
            translated_raw.extend(translate_mock(chunk, genre, style))
            continue
        if provider in {"openai_compatible", "pollinations"}:
            try:
                translated_raw.extend(call_openai_compatible(chunk, options, genre_data))
                continue
            except Exception as exc:  # noqa: BLE001 - returned to UI
                provider_errors.append(str(exc))
                raise
        raise ValueError(f"Unsupported translation provider: {provider}")
    log_progress(f"All chunks done. Normalizing {len(translated_raw)} translated items...")

    translated, review_flags = normalize_translated(source_segments, translated_raw, style)
    for error in provider_errors:
        review_flags.append({"severity": "error", "code": "provider_error", "message": error})

    vi_json = subtitles_dir / "vi_translated.json"
    vi_srt = subtitles_dir / "vi_subtitle.srt"
    vi_txt = subtitles_dir / "vi_subtitle.txt"
    voice_json = subtitles_dir / "vi_voice_text.json"
    voice_txt = subtitles_dir / "vi_voice_text.txt"
    flags_json = subtitles_dir / "translation_review_flags.json"

    safe_options = {key: value for key, value in options.items() if key.lower() not in {"api_key", "token", "authorization"}}
    if provider == "pollinations":
        provider_model = clean_text(options.get("model")) or "openai-fast"
    else:
        provider_model = clean_text(options.get("model", ""))
    result = {
        "ok": True,
        "project_dir": str(project_dir),
        "genre": genre,
        "genre_label": genre_data.get("label", genre),
        "provider": provider,
        "provider_model": provider_model,
        "style": style,
        "options": safe_options,
        "segments": translated,
        "segment_count": len(translated),
        "review_flags": review_flags,
        "timings": {"total": round(time.perf_counter() - started, 3)},
        "outputs": {
            "vi_json": str(vi_json),
            "vi_srt": str(vi_srt),
            "vi_txt": str(vi_txt),
            "vi_voice_json": str(voice_json),
            "vi_voice_txt": str(voice_txt),
            "review_flags": str(flags_json),
        },
    }
    json_dump(vi_json, result)
    write_srt(vi_srt, translated, "vi_subtitle")
    write_txt(vi_txt, [item["vi_subtitle"] for item in translated])
    json_dump(voice_json, {"segments": translated})
    write_txt(voice_txt, [item["vi_voice_text"] for item in translated])
    json_dump(flags_json, review_flags)
    json_dump(logs_dir / "translation_performance.json", result["timings"])
    log_progress(
        f"Phase 2 finished in {result['timings']['total']:.2f}s "
        f"({result['segment_count']} vi segments, {len(review_flags)} review flags)"
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", required=True)
    parser.add_argument("--options-json", default="{}")
    args = parser.parse_args()
    try:
        options = json.loads(args.options_json)
        result = translate_project(Path(args.project_dir), options)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
