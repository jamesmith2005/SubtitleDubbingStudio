#!/usr/bin/env python
"""Phase 1 media pipeline: MP4 -> source subtitle candidates -> fused subtitle.

FFmpeg/FFprobe are required. CapCut online ASR is the default source; legacy
embedded subtitle, OCR, and local Whisper adapters remain available for
backward compatibility with existing project options.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


SRT_BLOCK_RE = re.compile(
    r"(?ms)^\s*(\d+)\s*\n"
    r"(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3}).*?\n"
    r"(.*?)(?=\n\s*\d+\s*\n\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->|\Z)"
)


@dataclass
class CmdResult:
    ok: bool
    code: int
    stdout: str
    stderr: str
    cmd: list[str]


def module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def command_path(name: str) -> str | None:
    return shutil.which(name)


def run_cmd(cmd: list[str], timeout: int | None = None) -> CmdResult:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return CmdResult(
            ok=proc.returncode == 0,
            code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            cmd=cmd,
        )
    except Exception as exc:  # noqa: BLE001 - returned to UI as structured failure
        return CmdResult(ok=False, code=-1, stdout="", stderr=str(exc), cmd=cmd)


def json_dump(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\ufeff", "").strip())


def parse_ts(value: str) -> float:
    hh, mm, rest = value.replace(",", ".").split(":")
    ss, ms = rest.split(".")
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000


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


def parse_srt(path: Path, source: str, confidence: float = 0.92) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    raw = path.read_text(encoding="utf-8", errors="replace")
    segments: list[dict[str, Any]] = []
    for match in SRT_BLOCK_RE.finditer(raw):
        idx = int(match.group(1))
        text = clean_text(re.sub(r"<[^>]+>", "", match.group(4)))
        if not text:
            continue
        start = parse_ts(match.group(2))
        end = parse_ts(match.group(3))
        if end <= start:
            continue
        segments.append(
            {
                "id": idx,
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                "source": source,
                "confidence": confidence,
                "needs_review": False,
            }
        )
    return segments


def write_srt(path: Path, segments: list[dict[str, Any]]) -> None:
    lines: list[str] = []
    for idx, item in enumerate(segments, start=1):
        text = clean_text(str(item.get("text", "")))
        if not text:
            continue
        lines.append(str(idx))
        lines.append(f"{srt_ts(float(item['start']))} --> {srt_ts(float(item['end']))}")
        lines.append(text)
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).strip() + ("\n" if lines else ""), encoding="utf-8")


def write_txt(path: Path, segments: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(clean_text(str(item.get("text", ""))) for item in segments if item.get("text")),
        encoding="utf-8",
    )


def project_id_for(input_path: Path) -> str:
    stat = input_path.stat()
    seed = f"{input_path.resolve()}::{stat.st_size}::{stat.st_mtime_ns}::{time.time_ns()}"
    return hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:12]


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def clamp_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def stage_input_file(input_path: Path, staged_path: Path) -> str:
    staged_path.parent.mkdir(parents=True, exist_ok=True)
    if staged_path.exists():
        staged_path.unlink()
    try:
        os.link(input_path, staged_path)
        return "hardlink"
    except OSError:
        shutil.copy2(input_path, staged_path)
        return "copy"


def segments_ok(data: dict[str, Any] | None) -> bool:
    return bool(data and data.get("status") == "ok" and data.get("segments"))


def skipped_source(reason: str) -> dict[str, Any]:
    return {"status": "skipped", "reason": reason, "segments": []}


def health() -> dict[str, Any]:
    easyocr_ready = module_available("easyocr")
    rapidocr_ready = module_available("rapidocr_onnxruntime")
    faster_whisper_ready = module_available("faster_whisper")
    capcut_online_ready = module_available("requests")
    return {
        "python": {
            "executable": sys.executable,
            "version": sys.version.split()[0],
        },
        "ffmpeg": {
            "path": command_path("ffmpeg"),
            "available": command_path("ffmpeg") is not None,
        },
        "ffprobe": {
            "path": command_path("ffprobe"),
            "available": command_path("ffprobe") is not None,
        },
        "ocr": {
            "paddleocr_module": module_available("paddleocr"),
            "paddle_module": module_available("paddle"),
            "rapidocr_module": rapidocr_ready,
            "easyocr_module": easyocr_ready,
            "tesseract_path": command_path("tesseract"),
            "cv2_module": module_available("cv2"),
            "ready": rapidocr_ready or easyocr_ready or module_available("paddleocr") or command_path("tesseract") is not None,
        },
        "asr": {
            "capcut_online": capcut_online_ready,
            "whisper_module": module_available("whisper"),
            "faster_whisper_module": faster_whisper_ready,
            "whisper_cli": command_path("whisper"),
            "whisper_cpp_cli": command_path("whisper-cli"),
            "ready": capcut_online_ready
            or module_available("whisper")
            or faster_whisper_ready
            or command_path("whisper") is not None
            or command_path("whisper-cli") is not None,
        },
    }


def ffprobe(input_path: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(input_path),
    ]
    result = run_cmd(cmd, timeout=120)
    if not result.ok:
        raise RuntimeError(result.stderr or result.stdout or "ffprobe failed")
    return json.loads(result.stdout)


def metadata_summary(probe: dict[str, Any]) -> dict[str, Any]:
    streams = probe.get("streams", [])
    fmt = probe.get("format", {})
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    subtitle_streams = [s for s in streams if s.get("codec_type") == "subtitle"]
    first_video = video_streams[0] if video_streams else {}
    return {
        "duration": float(fmt.get("duration") or 0),
        "format_name": fmt.get("format_name"),
        "size": int(fmt.get("size") or 0),
        "width": first_video.get("width"),
        "height": first_video.get("height"),
        "video_codec": first_video.get("codec_name"),
        "audio_streams": len(audio_streams),
        "subtitle_streams": len(subtitle_streams),
        "streams": {
            "video": video_streams,
            "audio": audio_streams,
            "subtitle": subtitle_streams,
        },
    }


def extract_embedded(input_path: Path, subtitles_dir: Path, probe: dict[str, Any]) -> dict[str, Any]:
    subtitle_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "subtitle"]
    out_srt = subtitles_dir / "embedded_raw.srt"
    raw_json = subtitles_dir / "embedded_raw.json"
    if not subtitle_streams:
        data = {
            "status": "skipped",
            "reason": "no_subtitle_stream",
            "segments": [],
            "path": None,
        }
        json_dump(raw_json, data)
        return data

    result = run_cmd(
        ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-i", str(input_path), "-map", "0:s:0", str(out_srt)],
        timeout=300,
    )
    if not result.ok:
        data = {
            "status": "failed",
            "reason": result.stderr or result.stdout or "ffmpeg subtitle extraction failed",
            "segments": [],
            "path": str(out_srt),
        }
        json_dump(raw_json, data)
        return data

    segments = parse_srt(out_srt, source="embedded", confidence=0.97)
    data = {
        "status": "ok",
        "segments": segments,
        "path": str(out_srt),
        "stream": subtitle_streams[0],
    }
    json_dump(raw_json, data)
    return data


def extract_audio(
    input_path: Path,
    audio_dir: Path,
    has_audio: bool,
    keep_master: bool = False,
    asr_engine: str = "capcut",
) -> dict[str, Any]:
    audio_dir.mkdir(parents=True, exist_ok=True)
    if not has_audio:
        return {
            "status": "skipped",
            "reason": "no_audio_stream",
            "master_wav": None,
            "asr_audio": None,
            "asr_wav": None,
        }

    master = audio_dir / "original_master.wav"
    use_capcut = asr_engine.strip().lower() in {"capcut", "capcut_asr", "capcut_online"}
    asr = audio_dir / ("capcut_asr.m4a" if use_capcut else "asr_16k_mono.wav")
    master_path: str | None = None
    if keep_master:
        master_result = run_cmd(
            [
                "ffmpeg",
                "-y",
                "-nostdin",
                "-loglevel",
                "error",
                "-i",
                str(input_path),
                "-map",
                "0:a:0",
                "-vn",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(master),
            ],
            timeout=900,
        )
        if not master_result.ok:
            return {
                "status": "failed",
                "reason": master_result.stderr or master_result.stdout,
                "master_wav": str(master),
                "asr_audio": str(asr),
                "asr_wav": str(asr),
            }
        master_path = str(master)

    asr_source = master if keep_master else input_path
    asr_args = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(asr_source),
        "-map",
        "0:a:0" if not keep_master else "0:a:0?",
        "-vn",
        "-ac",
        "1",
    ]
    if use_capcut:
        asr_args.extend(["-ar", "44100", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart"])
    else:
        asr_args.extend(["-ar", "16000", "-c:a", "pcm_s16le"])
    asr_args.append(str(asr))
    asr_result = run_cmd(asr_args, timeout=900)
    if not asr_result.ok:
        return {
            "status": "failed",
            "reason": asr_result.stderr or asr_result.stdout,
            "master_wav": str(master),
            "asr_audio": str(asr),
            "asr_wav": str(asr),
        }

    return {
        "status": "ok",
        "master_wav": master_path,
        "asr_audio": str(asr),
        "asr_wav": None if use_capcut else str(asr),
        "engine": "capcut" if use_capcut else "whisper",
    }


def sample_ocr_frames(
    input_path: Path,
    frames_dir: Path,
    roi: dict[str, Any],
    fps: float = 1.0,
    scale_width: int = 1280,
) -> dict[str, Any]:
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old_frame in frames_dir.glob("ocr_sample_*.jpg"):
        old_frame.unlink(missing_ok=True)
    x = float(roi.get("x", 0.05))
    y = float(roi.get("y", 0.45))
    width = float(roi.get("width", 0.9))
    height = float(roi.get("height", 0.5))
    scale_width = max(480, min(1920, int(scale_width or 1280)))
    crop = f"crop=iw*{width}:ih*{height}:iw*{x}:ih*{y},scale={scale_width}:-2"
    pattern = frames_dir / "ocr_sample_%04d.jpg"
    result = run_cmd(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-vf",
            f"fps={fps},{crop}",
            "-q:v",
            "4",
            str(pattern),
        ],
        timeout=900,
    )
    samples = sorted(str(p) for p in frames_dir.glob("ocr_sample_*.jpg"))
    return {
        "status": "ok" if result.ok else "failed",
        "reason": None if result.ok else result.stderr or result.stdout,
        "sample_count": len(samples),
        "samples": samples,
        "fps": fps,
        "scale_width": scale_width,
        "roi": {"x": x, "y": y, "width": width, "height": height},
    }


def ocr_frame_timestamp(frame_path: Path, fallback_index: int, fps: float) -> float:
    match = re.search(r"ocr_sample_(\d+)\.jpg$", frame_path.name)
    if match:
        return max(0, int(match.group(1)) - 1) / max(0.001, fps)
    return fallback_index / max(0.001, fps)


def select_changed_ocr_samples(frames_info: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    if not truthy(options.get("ocr_select_changed", True)):
        return frames_info
    if not module_available("cv2"):
        return {**frames_info, "selection": {"enabled": False, "reason": "cv2_missing"}}

    import cv2  # type: ignore
    import numpy as np  # type: ignore

    fps = float(frames_info.get("fps") or 1.0)
    threshold = clamp_float(options.get("ocr_change_threshold"), 0.045, 0.005, 0.25)
    max_gap = clamp_float(options.get("ocr_max_gap"), 1.6, 0.5, 4.0)
    min_gap = clamp_float(options.get("ocr_min_gap"), 0.45, 0.0, 2.0)
    samples = [Path(item) for item in frames_info.get("samples", [])]
    selected: list[str] = []
    last_kept_sig: Any | None = None
    last_kept_time = -9999.0

    for idx, frame_path in enumerate(samples):
        image = cv2.imread(str(frame_path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            continue
        small = cv2.resize(image, (256, 96), interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (3, 3), 0)
        signature = cv2.Canny(small, 70, 180)
        timestamp = ocr_frame_timestamp(frame_path, idx, fps)

        if last_kept_sig is None:
            keep = True
            diff = 1.0
        else:
            diff = float(np.mean(cv2.absdiff(signature, last_kept_sig)) / 255.0)
            enough_gap = timestamp - last_kept_time >= min_gap
            keep = enough_gap and (diff >= threshold or timestamp - last_kept_time >= max_gap)

        if keep:
            selected.append(str(frame_path))
            last_kept_sig = signature
            last_kept_time = timestamp

    if not selected and samples:
        selected = [str(samples[0])]

    return {
        **frames_info,
        "samples": selected,
        "sample_count": len(selected),
        "selection": {
            "enabled": True,
            "original_count": len(samples),
            "selected_count": len(selected),
            "change_threshold": threshold,
            "min_gap": min_gap,
            "max_gap": max_gap,
        },
    }


def normalize_ocr_text(text: str) -> str:
    text = clean_text(text)
    text = re.sub(r"[|｜_~·•●]+", "", text)
    return text.strip()


def similar_text(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a in b or b in a:
        shorter = min(len(a), len(b))
        longer = max(len(a), len(b))
        return shorter >= 4 and shorter / longer >= 0.72
        return False


def build_ocr_segments(raw_items: list[dict[str, Any]], fps: float) -> list[dict[str, Any]]:
    if not raw_items:
        return []

    groups: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None
    frame_step = 1.0 / max(0.001, fps)
    for item in raw_items:
        if active and item["time"] <= active["end"] + frame_step * 1.6 and similar_text(active["text"], item["text"]):
            active["end"] = item["time"] + frame_step
            active["texts"].append(item["text"])
            active["confs"].append(item["confidence"])
            continue
        if active:
            groups.append(active)
        active = {
            "start": item["time"],
            "end": item["time"] + frame_step,
            "text": item["text"],
            "texts": [item["text"]],
            "confs": [item["confidence"]],
        }
    if active:
        groups.append(active)

    segments: list[dict[str, Any]] = []
    for idx, group in enumerate(groups, start=1):
        text_counts: dict[str, int] = {}
        for text in group["texts"]:
            text_counts[text] = text_counts.get(text, 0) + 1
        best_text = max(text_counts.items(), key=lambda item: (item[1], len(item[0])))[0]
        confidence = sum(group["confs"]) / max(1, len(group["confs"]))
        if group["end"] - group["start"] < 0.25:
            continue
        segments.append(
            {
                "id": idx,
                "start": round(float(group["start"]), 3),
                "end": round(float(group["end"]), 3),
                "text": best_text,
                "source": "ocr",
                "confidence": round(confidence, 3),
                "needs_review": confidence < 0.45,
            }
        )
    return segments


def rapidocr_segments(frames_info: dict[str, Any]) -> list[dict[str, Any]]:
    from rapidocr_onnxruntime import RapidOCR  # type: ignore

    with contextlib.redirect_stdout(sys.stderr):
        reader = RapidOCR()
    fps = float(frames_info.get("fps") or 1.0)
    samples = [Path(item) for item in frames_info.get("samples", [])]
    raw_items: list[dict[str, Any]] = []

    for idx, frame_path in enumerate(samples):
        timestamp = ocr_frame_timestamp(frame_path, idx, fps)
        if not frame_path.exists():
            continue
        with contextlib.redirect_stdout(sys.stderr):
            results, _ = reader(str(frame_path))
        parts: list[str] = []
        confs: list[float] = []
        for item in results or []:
            text = normalize_ocr_text(str(item[1] if len(item) > 1 else ""))
            conf = float(item[2] if len(item) > 2 else 0)
            if len(text) < 2 or conf < 0.28:
                continue
            parts.append(text)
            confs.append(conf)
        text = normalize_ocr_text(" ".join(parts))
        if text:
            raw_items.append(
                {
                    "time": round(timestamp, 3),
                    "text": text,
                    "confidence": round(sum(confs) / max(1, len(confs)), 3),
                    "frame": str(frame_path),
                }
            )

    return build_ocr_segments(raw_items, fps)


def easyocr_segments(frames_info: dict[str, Any]) -> list[dict[str, Any]]:
    import easyocr  # type: ignore

    langs = os.environ.get("SUBTITLE_STUDIO_OCR_LANGS", "ch_sim,en").split(",")
    use_gpu = os.environ.get("SUBTITLE_STUDIO_OCR_GPU", "auto").lower()
    if use_gpu == "auto":
        try:
            import torch  # type: ignore

            gpu = bool(torch.cuda.is_available())
        except Exception:
            gpu = False
    else:
        gpu = use_gpu in {"1", "true", "yes"}

    with contextlib.redirect_stdout(sys.stderr):
        reader = easyocr.Reader([item.strip() for item in langs if item.strip()], gpu=gpu, verbose=False)
    fps = float(frames_info.get("fps") or 2.0)
    samples = [Path(item) for item in frames_info.get("samples", [])]
    raw_items: list[dict[str, Any]] = []

    for idx, frame_path in enumerate(samples):
        timestamp = ocr_frame_timestamp(frame_path, idx, fps)
        if not frame_path.exists():
            continue
        with contextlib.redirect_stdout(sys.stderr):
            results = reader.readtext(
                str(frame_path),
                detail=1,
                paragraph=False,
                decoder="greedy",
                beamWidth=1,
                canvas_size=int(os.environ.get("SUBTITLE_STUDIO_OCR_CANVAS", "1280")),
                mag_ratio=1.0,
            )
        parts: list[str] = []
        confs: list[float] = []
        for item in results:
            text = normalize_ocr_text(str(item[1] if len(item) > 1 else ""))
            conf = float(item[2] if len(item) > 2 else 0)
            if len(text) < 2 or conf < 0.18:
                continue
            parts.append(text)
            confs.append(conf)
        text = normalize_ocr_text(" ".join(parts))
        if text:
            raw_items.append(
                {
                    "time": round(timestamp, 3),
                    "text": text,
                    "confidence": round(sum(confs) / max(1, len(confs)), 3),
                    "frame": str(frame_path),
                }
            )

    if not raw_items:
        return []

    groups: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None
    frame_step = 1.0 / fps
    for item in raw_items:
        if active and item["time"] <= active["end"] + frame_step * 1.6 and similar_text(active["text"], item["text"]):
            active["end"] = item["time"] + frame_step
            active["texts"].append(item["text"])
            active["confs"].append(item["confidence"])
            continue
        if active:
            groups.append(active)
        active = {
            "start": item["time"],
            "end": item["time"] + frame_step,
            "text": item["text"],
            "texts": [item["text"]],
            "confs": [item["confidence"]],
        }
    if active:
        groups.append(active)

    segments: list[dict[str, Any]] = []
    for idx, group in enumerate(groups, start=1):
        text_counts: dict[str, int] = {}
        for text in group["texts"]:
            text_counts[text] = text_counts.get(text, 0) + 1
        best_text = max(text_counts.items(), key=lambda item: (item[1], len(item[0])))[0]
        confidence = sum(group["confs"]) / max(1, len(group["confs"]))
        if group["end"] - group["start"] < 0.25:
            continue
        segments.append(
            {
                "id": idx,
                "start": round(float(group["start"]), 3),
                "end": round(float(group["end"]), 3),
                "text": best_text,
                "source": "ocr",
                "confidence": round(confidence, 3),
                "needs_review": confidence < 0.45,
            }
        )
    return segments


def run_ocr(input_path: Path, project_dir: Path, options: dict[str, Any]) -> dict[str, Any]:
    subtitles_dir = project_dir / "subtitles"
    raw_json = subtitles_dir / "zh_ocr_raw.json"
    ocr_fps = clamp_float(
        options.get("ocr_fps", os.environ.get("SUBTITLE_STUDIO_OCR_FPS", 1.0)),
        1.0,
        0.25,
        4.0,
    )
    ocr_scale_width = int(clamp_float(options.get("ocr_scale_width", 1280), 1280, 480, 1920))
    frames_info = sample_ocr_frames(
        input_path,
        project_dir / "frames" / "ocr_samples",
        options.get("ocr_roi", {}),
        fps=ocr_fps,
        scale_width=ocr_scale_width,
    )
    frames_info = select_changed_ocr_samples(frames_info, options)

    if not health()["ocr"]["ready"]:
        data = {
            "status": "missing_engine",
            "reason": "No EasyOCR/PaddleOCR/Tesseract engine is installed yet.",
            "segments": [],
            "frames": frames_info,
        }
        json_dump(raw_json, data)
        return data

    preferred_engine = str(options.get("ocr_engine", os.environ.get("SUBTITLE_STUDIO_OCR_ENGINE", "rapidocr"))).lower()
    if module_available("rapidocr_onnxruntime") and preferred_engine in {"rapidocr", "auto", "onnx"}:
        try:
            segments = rapidocr_segments(frames_info)
            data = {
                "status": "ok" if segments else "empty",
                "reason": None if segments else "OCR ran but did not detect subtitle text in the selected ROI.",
                "segments": segments,
                "frames": {**frames_info, "samples": frames_info.get("samples", [])[:20]},
                "engine": "rapidocr_onnxruntime",
            }
            json_dump(raw_json, data)
            return data
        except Exception as exc:  # noqa: BLE001 - fallback to EasyOCR if available
            if not module_available("easyocr"):
                data = {
                    "status": "failed",
                    "reason": f"RapidOCR failed: {exc}",
                    "segments": [],
                    "frames": {**frames_info, "samples": frames_info.get("samples", [])[:20]},
                    "engine": "rapidocr_onnxruntime",
                }
                json_dump(raw_json, data)
                return data

    if module_available("easyocr"):
        try:
            segments = easyocr_segments(frames_info)
            data = {
                "status": "ok" if segments else "empty",
                "reason": None if segments else "OCR ran but did not detect subtitle text in the selected ROI.",
                "segments": segments,
                "frames": {**frames_info, "samples": frames_info.get("samples", [])[:20]},
                "engine": "easyocr",
            }
            json_dump(raw_json, data)
            return data
        except Exception as exc:  # noqa: BLE001 - adapter boundary
            data = {
                "status": "failed",
                "reason": f"EasyOCR failed: {exc}",
                "segments": [],
                "frames": {**frames_info, "samples": frames_info.get("samples", [])[:20]},
                "engine": "easyocr",
            }
            json_dump(raw_json, data)
            return data

    data = {
        "status": "not_implemented",
        "reason": "An OCR engine is detected but no adapter is wired for it yet.",
        "segments": [],
        "frames": frames_info,
    }
    json_dump(raw_json, data)
    return data


def run_asr(asr_wav: str | None, project_dir: Path, language: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    subtitles_dir = project_dir / "subtitles"
    raw_json = subtitles_dir / "zh_asr_raw.json"
    options = options or {}
    if not asr_wav:
        data = {"status": "skipped", "reason": "no_asr_audio", "segments": []}
        json_dump(raw_json, data)
        return data

    asr_engine = str(options.get("asr_engine") or "capcut").strip().lower()
    if asr_engine in {"capcut", "capcut_asr", "capcut_online"}:
        try:
            from capcut_asr import recognize_file

            data = recognize_file(asr_wav, language=language or "auto")
            data["audio"] = asr_wav
        except Exception as exc:  # noqa: BLE001 - external service boundary
            data = {
                "status": "failed",
                "reason": f"CapCut ASR failed: {exc}",
                "segments": [],
                "audio": asr_wav,
                "engine": "capcut_online_asr",
            }
        json_dump(raw_json, data)
        return data

    h = health()["asr"]
    if not h["ready"]:
        data = {
            "status": "missing_engine",
            "reason": "No Whisper/faster-whisper/whisper.cpp engine is installed yet.",
            "segments": [],
            "audio": asr_wav,
        }
        json_dump(raw_json, data)
        return data

    if h.get("faster_whisper_module"):
        try:
            from faster_whisper import WhisperModel  # type: ignore

            model_name = os.environ.get("SUBTITLE_STUDIO_ASR_MODEL", "small")
            device = os.environ.get("SUBTITLE_STUDIO_ASR_DEVICE", "cpu")
            compute_type = os.environ.get("SUBTITLE_STUDIO_ASR_COMPUTE", "int8")
            cpu_threads = int(
                clamp_float(
                    options.get("asr_cpu_threads", os.environ.get("SUBTITLE_STUDIO_ASR_CPU_THREADS", os.cpu_count() or 4)),
                    float(os.cpu_count() or 4),
                    1,
                    float(os.cpu_count() or 4),
                )
            )
            beam_size = int(
                clamp_float(
                    options.get("asr_beam_size", os.environ.get("SUBTITLE_STUDIO_ASR_BEAM_SIZE", 1)),
                    1,
                    1,
                    5,
                )
            )
            model = WhisperModel(model_name, device=device, compute_type=compute_type, cpu_threads=cpu_threads)
            lang = None if not language or language == "auto" else language
            generated, info = model.transcribe(
                asr_wav,
                language=lang,
                vad_filter=True,
                beam_size=beam_size,
                condition_on_previous_text=True,
            )
            segments = []
            for idx, item in enumerate(generated, start=1):
                text = clean_text(item.text)
                if not text:
                    continue
                segments.append(
                    {
                        "id": idx,
                        "start": round(float(item.start), 3),
                        "end": round(float(item.end), 3),
                        "text": text,
                        "source": "asr",
                        "confidence": 0.78,
                        "needs_review": False,
                    }
                )
            out = {
                "status": "ok" if segments else "empty",
                "reason": None if segments else "ASR ran but no speech text was detected.",
                "segments": segments,
                "audio": asr_wav,
                "engine": "faster_whisper",
                "model": model_name,
                "beam_size": beam_size,
                "cpu_threads": cpu_threads,
                "language": getattr(info, "language", None),
                "language_probability": getattr(info, "language_probability", None),
            }
            json_dump(raw_json, out)
            return out
        except Exception as exc:  # noqa: BLE001 - adapter boundary
            data = {
                "status": "failed",
                "reason": f"faster-whisper failed: {exc}",
                "segments": [],
                "audio": asr_wav,
                "engine": "faster_whisper",
            }
            json_dump(raw_json, data)
            return data

    whisper_cli = h.get("whisper_cli")
    if whisper_cli:
        work_dir = subtitles_dir / "asr_work"
        work_dir.mkdir(parents=True, exist_ok=True)
        cmd = [whisper_cli, asr_wav, "--output_dir", str(work_dir), "--output_format", "json", "--task", "transcribe"]
        if language and language != "auto":
            cmd.extend(["--language", language])
        result = run_cmd(cmd, timeout=7200)
        if result.ok:
            json_files = sorted(work_dir.glob("*.json"))
            if json_files:
                data = read_json(json_files[0])
                segments = [
                    {
                        "id": idx + 1,
                        "start": round(float(item.get("start", 0)), 3),
                        "end": round(float(item.get("end", 0)), 3),
                        "text": clean_text(str(item.get("text", ""))),
                        "source": "asr",
                        "confidence": 0.78,
                        "needs_review": False,
                    }
                    for idx, item in enumerate(data.get("segments", []))
                    if clean_text(str(item.get("text", "")))
                ]
                out = {"status": "ok", "segments": segments, "audio": asr_wav, "engine": "whisper_cli"}
                json_dump(raw_json, out)
                return out
        data = {
            "status": "failed",
            "reason": result.stderr or result.stdout or "whisper CLI failed",
            "segments": [],
            "audio": asr_wav,
        }
        json_dump(raw_json, data)
        return data

    data = {
        "status": "not_implemented",
        "reason": "ASR module is detected, but this build currently needs a CLI adapter.",
        "segments": [],
        "audio": asr_wav,
    }
    json_dump(raw_json, data)
    return data


def validate_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flags: list[dict[str, Any]] = []
    prev_end = -1.0
    for item in segments:
        start = float(item.get("start", 0))
        end = float(item.get("end", 0))
        if end <= start:
            flags.append({"severity": "error", "segment_id": item.get("id"), "code": "bad_time_range"})
        if start < prev_end - 0.03:
            flags.append({"severity": "warn", "segment_id": item.get("id"), "code": "overlap"})
        prev_end = max(prev_end, end)
        if len(str(item.get("text", ""))) > 90:
            flags.append({"severity": "warn", "segment_id": item.get("id"), "code": "long_text"})
    return flags


def fuse_sources(
    embedded: dict[str, Any] | None,
    ocr: dict[str, Any] | None,
    asr: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    review_flags: list[dict[str, Any]] = []
    source_order = [
        ("embedded", embedded),
        ("ocr", ocr),
        ("asr", asr),
    ]
    for name, data in source_order:
        if data and data.get("status") == "ok" and data.get("segments"):
            segments = data["segments"]
            return segments, review_flags + validate_segments(segments), name

    for name, data in source_order:
        if data and data.get("status") in {"missing_engine", "failed", "not_implemented"}:
            review_flags.append(
                {
                    "severity": "warn",
                    "source": name,
                    "code": str(data.get("status")),
                    "message": str(data.get("reason", "")),
                }
            )

    review_flags.append(
        {
            "severity": "error",
            "code": "no_subtitle_segments",
            "message": "No subtitle segment was produced by embedded/OCR/ASR sources.",
        }
    )
    return [], review_flags, "none"


def run_phase1(input_path: Path, project_root: Path, options: dict[str, Any]) -> dict[str, Any]:
    if input_path.suffix.lower() != ".mp4":
        raise ValueError("Phase 1 currently accepts .mp4 files only.")
    if not input_path.exists():
        raise FileNotFoundError(str(input_path))

    h = health()
    if not h["ffmpeg"]["available"] or not h["ffprobe"]["available"]:
        raise RuntimeError("FFmpeg and FFprobe are required.")

    started_at = time.perf_counter()
    timings: dict[str, float] = {}

    def timed(name: str, callback: Any) -> Any:
        step_start = time.perf_counter()
        try:
            return callback()
        finally:
            timings[name] = round(time.perf_counter() - step_start, 3)

    project_id = project_id_for(input_path)
    project_dir = project_root / project_id
    source_dir = project_dir / "source"
    metadata_dir = project_dir / "metadata"
    audio_dir = project_dir / "audio"
    subtitles_dir = project_dir / "subtitles"
    logs_dir = project_dir / "logs"
    for folder in [source_dir, metadata_dir, audio_dir, subtitles_dir, logs_dir]:
        folder.mkdir(parents=True, exist_ok=True)

    copied_input = source_dir / "input.mp4"
    stage_method = timed("stage_input", lambda: stage_input_file(input_path, copied_input))

    probe = timed("ffprobe", lambda: ffprobe(copied_input))
    summary = metadata_summary(probe)
    json_dump(metadata_dir / "probe.json", probe)
    json_dump(metadata_dir / "summary.json", summary)

    strategy = "embedded_first_selected_sources"
    embedded_short_circuit = False

    embedded_data: dict[str, Any] | None = None
    ocr_data: dict[str, Any] | None = None
    asr_data: dict[str, Any] | None = None
    audio_data: dict[str, Any] | None = None

    if bool(options.get("embedded", True)):
        embedded_data = timed("embedded", lambda: extract_embedded(copied_input, subtitles_dir, probe))

    embedded_short_circuit = segments_ok(embedded_data)
    if embedded_short_circuit:
        if bool(options.get("ocr", True)):
            ocr_data = skipped_source("embedded_subtitle_ok")
        if bool(options.get("asr", True)):
            asr_data = skipped_source("embedded_subtitle_ok")
            audio_data = {"status": "skipped", "reason": "embedded_subtitle_ok"}
    else:
        if bool(options.get("ocr", True)):
            ocr_data = timed("ocr", lambda: run_ocr(copied_input, project_dir, options))

        if bool(options.get("asr", True)):
            keep_master_audio = truthy(options.get("keep_master_audio", False))
            asr_engine = str(options.get("asr_engine") or "capcut")
            audio_data = timed(
                "audio_extract",
                lambda: extract_audio(
                    copied_input,
                    audio_dir,
                    summary["audio_streams"] > 0,
                    keep_master=keep_master_audio,
                    asr_engine=asr_engine,
                ),
            )
            asr_data = timed(
                "asr",
                lambda: run_asr(
                    audio_data.get("asr_audio") if audio_data else None,
                    project_dir,
                    str(options.get("source_language", "auto")),
                    options,
                ),
            )

    fused_segments, review_flags, selected_source = fuse_sources(embedded_data, ocr_data, asr_data)

    fused_json = subtitles_dir / "zh_fused.json"
    source_srt = subtitles_dir / "source_original.srt"
    source_txt = subtitles_dir / "source_original.txt"
    flags_json = subtitles_dir / "review_flags.json"

    json_dump(
        fused_json,
        {
            "status": "ok" if fused_segments else "empty",
            "selected_source": selected_source,
            "segments": fused_segments,
        },
    )
    write_srt(source_srt, fused_segments)
    write_txt(source_txt, fused_segments)
    json_dump(flags_json, review_flags)
    timings["total"] = round(time.perf_counter() - started_at, 3)
    performance = {
        "strategy": strategy,
        "embedded_short_circuit": embedded_short_circuit,
        "stage_method": stage_method,
        "timings": timings,
    }
    json_dump(logs_dir / "performance.json", performance)

    return {
        "ok": True,
        "project_id": project_id,
        "project_dir": str(project_dir),
        "input": str(copied_input),
        "options": options,
        "performance": performance,
        "timings": timings,
        "health": h,
        "metadata": summary,
        "sources": {
            "embedded": embedded_data or {"status": "disabled", "segments": []},
            "ocr": ocr_data or {"status": "disabled", "segments": []},
            "asr": asr_data or {"status": "disabled", "segments": []},
        },
        "audio": audio_data or {"status": "disabled"},
        "fusion": {
            "selected_source": selected_source,
            "segment_count": len(fused_segments),
            "segments": fused_segments,
        },
        "outputs": {
            "fused_json": str(fused_json),
            "source_srt": str(source_srt),
            "source_txt": str(source_txt),
            "review_flags": str(flags_json),
            "probe_json": str(metadata_dir / "probe.json"),
            "performance_json": str(logs_dir / "performance.json"),
        },
        "review_flags": review_flags,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--input")
    parser.add_argument("--project-root")
    parser.add_argument("--options-json", default="{}")
    args = parser.parse_args()

    try:
        if args.health:
            print(json.dumps(health(), ensure_ascii=False))
            return 0

        if not args.input or not args.project_root:
            raise ValueError("--input and --project-root are required")

        options = json.loads(args.options_json)
        result = run_phase1(Path(args.input), Path(args.project_root), options)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001 - command-line boundary
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
