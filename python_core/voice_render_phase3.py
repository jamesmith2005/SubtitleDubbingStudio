#!/usr/bin/env python
"""Phase 3: CapCut voice synthesis + Vietnamese subtitle burn-in + final render."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


def run_cmd(cmd: list[str], timeout: int | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=env,
    )


def json_dump(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\ufeff", "").strip())


def ass_ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    cs_total = int(round(seconds * 100))
    hh = cs_total // 360000
    cs_total %= 360000
    mm = cs_total // 6000
    cs_total %= 6000
    ss = cs_total // 100
    cs = cs_total % 100
    return f"{hh}:{mm:02d}:{ss:02d}.{cs:02d}"


def ass_escape(text: str) -> str:
    return clean_text(text).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def ffmpeg_filter_path(path: Path) -> str:
    value = path.resolve().as_posix()
    value = value.replace(":", "\\:")
    value = value.replace("'", "\\'")
    return value


def has_audio_stream(input_path: Path) -> bool:
    result = run_cmd(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index",
            "-of",
            "json",
            str(input_path),
        ],
        timeout=120,
    )
    if result.returncode != 0:
        return False
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    return bool(data.get("streams"))


def write_ass(path: Path, segments: list[dict[str, Any]]) -> None:
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1920",
        "PlayResY: 1080",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Arial,56,&H00FFFFFF,&H000000FF,&H00000000,&H78000000,1,0,0,0,100,100,0,0,1,3,1,2,90,90,70,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for item in segments:
        text = ass_escape(item.get("vi_subtitle") or item.get("text") or "")
        if not text:
            continue
        lines.append(
            f"Dialogue: 0,{ass_ts(float(item['start']))},{ass_ts(float(item['end']))},Default,,0,0,0,,{text}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_vi_segments(project_dir: Path) -> list[dict[str, Any]]:
    vi_json = project_dir / "subtitles" / "vi_translated.json"
    if not vi_json.exists():
        raise FileNotFoundError("Vietnamese subtitle not found. Run phase 2 first.")
    data = read_json(vi_json)
    segments = data.get("segments", [])
    if not isinstance(segments, list) or not segments:
        raise ValueError("Vietnamese subtitle is empty.")
    return segments


def synthesize_capcut_voice(project_root: Path, project_dir: Path, options: dict[str, Any]) -> dict[str, Any]:
    voice_dir = project_dir / "voice" / "capcut"
    input_json = project_dir / "subtitles" / "vi_translated.json"
    script = project_root / "scripts" / "capcut-tts-segments.cjs"
    node = options.get("node_path") or shutil.which("node")
    if not node:
        raise RuntimeError("Node.js is required for CapCut TTS phase.")

    cmd = [
        str(node),
        str(script),
        "--input",
        str(input_json),
        "--output-dir",
        str(voice_dir),
        "--voice-type",
        str(options["voice_type"]),
        "--resource-id",
        str(options["resource_id"]),
        "--rate",
        str(options.get("rate", "1")),
        "--timeout-ms",
        str(int(options.get("timeout_ms", 180000))),
        "--reuse",
        "1" if options.get("reuse", True) else "0",
    ]
    env = os.environ.copy()
    env["CAPCUT_DEVICE_JSON"] = str(project_root / "data" / "device.json")
    result = run_cmd(cmd, timeout=int(options.get("batch_timeout_sec", 7200)), env=env)
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout or "CapCut TTS failed")
    return json.loads(result.stdout)


def render_video(
    input_path: Path,
    project_dir: Path,
    vi_segments: list[dict[str, Any]],
    voice_manifest: dict[str, Any],
    options: dict[str, Any],
) -> dict[str, Any]:
    render_dir = project_dir / "render"
    render_dir.mkdir(parents=True, exist_ok=True)
    ass_path = render_dir / "vi_subtitle.ass"
    output_path = render_dir / "final_vi_voice.mp4"
    write_ass(ass_path, vi_segments)

    voice_segments = [item for item in voice_manifest.get("segments", []) if Path(item.get("file", "")).exists()]
    if not voice_segments:
        raise ValueError("No CapCut voice segments were generated.")

    cmd = ["ffmpeg", "-y", "-i", str(input_path)]
    for item in voice_segments:
        cmd.extend(["-i", str(item["file"])])

    original_volume = max(0.0, min(2.0, float(options.get("original_volume", 0.25))))
    voice_volume = max(0.0, min(2.0, float(options.get("voice_volume", 1.0))))
    filter_parts: list[str] = [f"[0:v]ass='{ffmpeg_filter_path(ass_path)}'[vout]"]
    audio_labels: list[str] = []

    if has_audio_stream(input_path) and original_volume > 0:
        filter_parts.append(f"[0:a]volume={original_volume:.4f}[a0]")
        audio_labels.append("[a0]")

    for idx, item in enumerate(voice_segments, start=1):
        delay_ms = max(0, int(round(float(item.get("start", 0)) * 1000)))
        label = f"[v{idx}]"
        filter_parts.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms},volume={voice_volume:.4f}{label}")
        audio_labels.append(label)

    if len(audio_labels) == 1:
        filter_parts.append(f"{audio_labels[0]}anull[aout]")
    else:
        filter_parts.append(f"{''.join(audio_labels)}amix=inputs={len(audio_labels)}:normalize=0:duration=longest[aout]")

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            str(options.get("preset", "veryfast")),
            "-crf",
            str(options.get("crf", 20)),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    result = run_cmd(cmd, timeout=int(options.get("render_timeout_sec", 7200)))
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout or "FFmpeg render failed")

    return {
        "output_video": str(output_path),
        "ass_subtitle": str(ass_path),
        "voice_segments": len(voice_segments),
        "original_volume": original_volume,
        "voice_volume": voice_volume,
    }


def run_phase3(project_dir: Path, input_path: Path, options: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    project_root = Path(__file__).resolve().parent.parent
    vi_segments = load_vi_segments(project_dir)
    voice_manifest = synthesize_capcut_voice(project_root, project_dir, options.get("voice", {}))
    render = render_video(input_path, project_dir, vi_segments, voice_manifest, options.get("render", {}))
    output = {
        "ok": True,
        "project_dir": str(project_dir),
        "input": str(input_path),
        "voice": voice_manifest.get("voice"),
        "voice_manifest": voice_manifest.get("manifest"),
        "render": render,
        "timings": {"total": round(time.perf_counter() - started, 3)},
    }
    json_dump(project_dir / "render" / "phase3_result.json", output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--options-json", default="{}")
    args = parser.parse_args()
    try:
        result = run_phase3(Path(args.project_dir), Path(args.input), json.loads(args.options_json))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
