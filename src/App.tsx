import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileVideo,
  FolderOpen,
  Gauge,
  Loader2,
  Play,
  RefreshCw,
  Subtitles,
} from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { openPath } from "@tauri-apps/plugin-opener";
import "./App.css";

type PhaseLogPayload = { phase: string; line: string };

const POLLINATIONS_MODELS: { value: string; label: string }[] = [
  { value: "openai-fast", label: "openai-fast (GPT-5 Nano / GPT-5.4 Nano - nhanh, rẻ)" },
  { value: "openai", label: "openai (GPT-5 Mini - cân bằng)" },
  { value: "openai-large", label: "openai-large (GPT-5 reasoning - chất lượng cao)" },
  { value: "gpt-5.4-mini", label: "gpt-5.4-mini (GPT-5.4 Mini)" },
  { value: "gpt-5.5", label: "gpt-5.5 (GPT-5.5 reasoning)" },
  { value: "claude-fast", label: "claude-fast" },
  { value: "claude", label: "claude" },
  { value: "gemini-fast", label: "gemini-fast" },
  { value: "grok", label: "grok" },
];

type OcrRoi = {
  x: number;
  y: number;
  width: number;
  height: number;
};

type Phase1Options = {
  embedded: boolean;
  ocr: boolean;
  asr: boolean;
  asr_engine: "capcut";
  source_language: string;
  ocr_fps: number;
  ocr_roi: OcrRoi;
};

type TranslationOptions = {
  genre: string;
  provider: "mock" | "openai_compatible" | "pollinations";
  style: "balanced" | "literal" | "natural" | "voice_short";
  endpoint: string;
  api_key: string;
  model: string;
  create_voice_text: boolean;
};

type EngineHealth = {
  python?: { executable: string; version: string };
  ffmpeg?: { path: string | null; available: boolean };
  ffprobe?: { path: string | null; available: boolean };
  ocr?: { ready: boolean; paddleocr_module: boolean; tesseract_path: string | null; cv2_module: boolean };
  asr?: {
    ready: boolean;
    capcut_online?: boolean;
    whisper_module: boolean;
    faster_whisper_module: boolean;
    whisper_cli: string | null;
    whisper_cpp_cli: string | null;
  };
};

type Segment = {
  id: number;
  start: number;
  end: number;
  text: string;
  source: string;
  confidence: number;
  needs_review?: boolean;
};

type TranslationSegment = Segment & {
  source_text: string;
  vi_subtitle: string;
  vi_voice_text: string;
  notes?: string[];
};

type CapCutVoice = {
  lan?: string;
  lang?: string;
  voice_type: string;
  display_name?: string;
  name?: string;
  resource_id: string;
};

type SourceResult = {
  status: string;
  reason?: string;
  segments?: Segment[];
  path?: string | null;
  sample_count?: number;
};

type Phase1Result = {
  ok: boolean;
  project_id: string;
  project_dir: string;
  input: string;
  health: EngineHealth;
  metadata: {
    duration: number;
    format_name?: string;
    size: number;
    width?: number;
    height?: number;
    video_codec?: string;
    audio_streams: number;
    subtitle_streams: number;
  };
  sources: {
    embedded: SourceResult;
    ocr: SourceResult;
    asr: SourceResult;
  };
  fusion: {
    selected_source: string;
    segment_count: number;
    segments: Segment[];
  };
  outputs: {
    fused_json: string;
    source_srt: string;
    source_txt: string;
    review_flags: string;
    probe_json: string;
  };
  review_flags: Array<{ severity: string; code: string; source?: string; message?: string }>;
  timings?: Record<string, number>;
  performance?: {
    strategy: string;
    embedded_short_circuit: boolean;
    stage_method: string;
    timings: Record<string, number>;
  };
};

type TranslationResult = {
  ok: boolean;
  project_dir: string;
  genre: string;
  genre_label: string;
  provider: string;
  style: string;
  segment_count: number;
  segments: TranslationSegment[];
  outputs: {
    vi_json: string;
    vi_srt: string;
    vi_txt: string;
    vi_voice_json: string;
    vi_voice_txt: string;
    review_flags: string;
  };
  review_flags: Array<{ severity: string; code: string; segment_id?: number; message?: string }>;
  timings?: Record<string, number>;
};

type Phase3Result = {
  ok: boolean;
  project_dir: string;
  input: string;
  voice?: CapCutVoice;
  voice_manifest?: string;
  render: {
    output_video: string;
    ass_subtitle: string;
    voice_segments: number;
    original_volume: number;
    voice_volume: number;
  };
  timings?: Record<string, number>;
};

type AspectMode = "auto" | "16/9" | "9/16" | "1/1" | "4/5";
type RoiResizeHandle = "nw" | "ne" | "sw" | "se";
type PreviewSubtitleMode = "source" | "vi";

const MIN_ROI_SIZE = 0.04;

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, value));
}

function ocrFpsAdvice(value: number) {
  if (value < 0.75) return "Rất nhanh cho video dài, nhưng timestamp sẽ thô hơn.";
  if (value <= 1.25) return "Khuyến nghị tối ưu: 1 FPS + lọc frame thay đổi.";
  if (value <= 2) return "Phù hợp khi phụ đề đổi nhanh, đổi lại OCR sẽ chậm hơn.";
  return "Chỉ nên dùng khi cần bắt timing rất gắt; tốc độ sẽ giảm rõ.";
}

const defaultOptions: Phase1Options = {
  embedded: false,
  ocr: false,
  asr: true,
  asr_engine: "capcut",
  source_language: "auto",
  ocr_fps: 1,
  ocr_roi: {
    x: 0.05,
    y: 0.45,
    width: 0.9,
    height: 0.5,
  },
};

const defaultTranslationOptions: TranslationOptions = {
  genre: "film_review",
  provider: "mock",
  style: "balanced",
  endpoint: "https://api.openai.com/v1/chat/completions",
  api_key: "",
  model: "gpt-4o-mini",
  create_voice_text: true,
};

const genreOptions = [
  ["film_review", "Review phim"],
  ["modern_crime", "Phim phá án hiện đại"],
  ["modern_romance", "Ngôn tình hiện đại"],
  ["family_drama", "Tình cảm gia đình"],
  ["palace_intrigue", "Cung đấu cổ trang"],
  ["xianxia", "Tiên hiệp / huyền huyễn"],
  ["wuxia", "Kiếm hiệp / võ hiệp"],
  ["sci_fi", "Khoa học viễn tưởng"],
  ["documentary", "Phim tài liệu"],
  ["technical", "Kỹ thuật / công nghệ"],
  ["finance_business", "Kinh doanh / tài chính"],
  ["health_medical", "Y tế / sức khỏe"],
  ["game_esports", "Game / eSports"],
  ["douyin_short", "Douyin / video ngắn"],
];

function formatSeconds(value: number) {
  if (!Number.isFinite(value)) return "00:00.000";
  const totalMs = Math.max(0, Math.round(value * 1000));
  const mm = Math.floor(totalMs / 60000);
  const ss = Math.floor((totalMs % 60000) / 1000);
  const ms = totalMs % 1000;
  return `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}.${String(ms).padStart(3, "0")}`;
}

function formatBytes(bytes: number) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "-";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function statusTone(status?: string) {
  if (status === "ok") return "ok";
  if (status === "disabled" || status === "skipped") return "muted";
  if (status === "missing_engine" || status === "not_implemented") return "warn";
  return "bad";
}

function StatusPill({ status }: { status?: string }) {
  return <span className={`pill ${statusTone(status)}`}>{status || "unknown"}</span>;
}

function capcutVoiceKey(voice: CapCutVoice) {
  return `${voice.voice_type}::${voice.resource_id}`;
}

function capcutVoiceLabel(voice: CapCutVoice) {
  const name = voice.display_name || voice.name || voice.voice_type;
  const language = voice.lang || voice.lan || "vi";
  return `${name} (${language})`;
}

function App() {
  const [selectedPath, setSelectedPath] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const [showSubtitlePreview, setShowSubtitlePreview] = useState(true);
  const [subtitleBox] = useState({ x: 0.5, y: 0.5, width: 0.82 });
  const [outputDir, setOutputDir] = useState("");
  const [aspectMode, setAspectMode] = useState<AspectMode>("auto");
  const [videoNatural, setVideoNatural] = useState({ width: 16, height: 9 });
  const [options, setOptions] = useState<Phase1Options>(defaultOptions);
  const [translationOptions, setTranslationOptions] = useState<TranslationOptions>(defaultTranslationOptions);
  const [terminalLines, setTerminalLines] = useState<string[]>([]);
  const [showTerminal, setShowTerminal] = useState(true);
  const terminalRef = useRef<HTMLDivElement | null>(null);
  const [capcutVoices, setCapcutVoices] = useState<CapCutVoice[]>([]);
  const [selectedVoiceKey, setSelectedVoiceKey] = useState("");
  const [voiceRate, setVoiceRate] = useState("1");
  const [originalVolumePct, setOriginalVolumePct] = useState(25);
  const [voiceVolumePct, setVoiceVolumePct] = useState(100);
  const [health, setHealth] = useState<EngineHealth | null>(null);
  const [result, setResult] = useState<Phase1Result | null>(null);
  const [translationResult, setTranslationResult] = useState<TranslationResult | null>(null);
  const [renderResult, setRenderResult] = useState<Phase3Result | null>(null);
  const [previewSubtitleMode, setPreviewSubtitleMode] = useState<PreviewSubtitleMode>("source");
  const [busy, setBusy] = useState(false);
  const [translationBusy, setTranslationBusy] = useState(false);
  const [fullBusy, setFullBusy] = useState(false);
  const [message, setMessage] = useState("Chọn một file MP4 để bắt đầu.");
  const [currentTime, setCurrentTime] = useState(0);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const frameRef = useRef<HTMLDivElement | null>(null);
  const roiResizeRef = useRef<RoiResizeHandle | null>(null);

  const previewAspect = useMemo(() => {
    if (aspectMode !== "auto") return aspectMode;
    if (videoNatural.width > 0 && videoNatural.height > 0) return `${videoNatural.width}/${videoNatural.height}`;
    return "16/9";
  }, [aspectMode, videoNatural]);
  const sourceSegments = result?.fusion?.segments || [];
  const viSegments = translationResult?.segments || [];
  const segments = previewSubtitleMode === "vi" && viSegments.length ? viSegments : sourceSegments;
  const currentSubtitle = segments.find((item) => currentTime >= item.start && currentTime <= item.end);
  const displayedSubtitle = currentSubtitle || (result ? segments[0] : undefined);
  const ocrFpsNote = ocrFpsAdvice(options.ocr_fps);
  const selectedVoice = capcutVoices.find((voice) => capcutVoiceKey(voice) === selectedVoiceKey) || capcutVoices[0] || null;
  const isWorking = busy || translationBusy || fullBusy;

  useEffect(() => {
    function pointerPosition(event: PointerEvent) {
      const frame = frameRef.current;
      if (!frame) return null;
      const rect = frame.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return null;
      return {
        x: clamp((event.clientX - rect.left) / rect.width, 0, 1),
        y: clamp((event.clientY - rect.top) / rect.height, 0, 1),
      };
    }

    function onPointerMove(event: PointerEvent) {
      const handle = roiResizeRef.current;
      if (!handle) return;
      const point = pointerPosition(event);
      if (!point) return;
      event.preventDefault();
      setOptions((prev) => {
        const roi = prev.ocr_roi;
        const right = roi.x + roi.width;
        const bottom = roi.y + roi.height;
        let next = roi;

        if (handle === "nw") {
          const x = clamp(point.x, 0, right - MIN_ROI_SIZE);
          const y = clamp(point.y, 0, bottom - MIN_ROI_SIZE);
          next = { x, y, width: right - x, height: bottom - y };
        }
        if (handle === "ne") {
          const y = clamp(point.y, 0, bottom - MIN_ROI_SIZE);
          next = { x: roi.x, y, width: clamp(point.x - roi.x, MIN_ROI_SIZE, 1 - roi.x), height: bottom - y };
        }
        if (handle === "sw") {
          const x = clamp(point.x, 0, right - MIN_ROI_SIZE);
          next = { x, y: roi.y, width: right - x, height: clamp(point.y - roi.y, MIN_ROI_SIZE, 1 - roi.y) };
        }
        if (handle === "se") {
          next = {
            x: roi.x,
            y: roi.y,
            width: clamp(point.x - roi.x, MIN_ROI_SIZE, 1 - roi.x),
            height: clamp(point.y - roi.y, MIN_ROI_SIZE, 1 - roi.y),
          };
        }

        return {
          ...prev,
          ocr_roi: {
            x: Number(next.x.toFixed(4)),
            y: Number(next.y.toFixed(4)),
            width: Number(next.width.toFixed(4)),
            height: Number(next.height.toFixed(4)),
          },
        };
      });
    }

    function onPointerUp() {
      roiResizeRef.current = null;
    }

    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", onPointerUp);
    return () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerUp);
    };
  }, []);

  async function loadHealth() {
    try {
      const data = await invoke<EngineHealth>("get_engine_health");
      setHealth(data);
    } catch (err) {
      setMessage(`Không kiểm tra được engine: ${String(err)}`);
    }
  }

  async function loadCapcutVoices() {
    try {
      const data = await invoke<CapCutVoice[]>("get_capcut_voices");
      setCapcutVoices(data);
      setSelectedVoiceKey((current) => current || (data[0] ? capcutVoiceKey(data[0]) : ""));
    } catch (err) {
      setMessage(`Khong tai duoc danh sach voice CapCut: ${String(err)}`);
    }
  }

  useEffect(() => {
    loadHealth();
    loadCapcutVoices();
  }, []);

  useEffect(() => {
    let unlisten: (() => void) | null = null;
    let cancelled = false;
    listen<PhaseLogPayload>("phase-log", (event) => {
      const payload = event.payload;
      if (!payload || typeof payload.line !== "string") return;
      const stamp = new Date().toLocaleTimeString("vi-VN", { hour12: false });
      const tag = payload.phase ? `[${payload.phase}]` : "";
      setTerminalLines((prev) => {
        const next = [...prev, `${stamp} ${tag} ${payload.line}`.trim()];
        return next.length > 800 ? next.slice(next.length - 800) : next;
      });
    })
      .then((fn) => {
        if (cancelled) {
          fn();
        } else {
          unlisten = fn;
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      if (unlisten) unlisten();
    };
  }, []);

  useEffect(() => {
    const el = terminalRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [terminalLines, showTerminal]);

  async function chooseFile() {
    const selected = await openDialog({
      multiple: false,
      directory: false,
      filters: [{ name: "MP4 video", extensions: ["mp4"] }],
    });
    if (typeof selected === "string") {
      setSelectedPath(selected);
      setPreviewUrl("");
      setResult(null);
      setTranslationResult(null);
      setRenderResult(null);
      setPreviewSubtitleMode("source");
      setCurrentTime(0);
      setVideoNatural({ width: 16, height: 9 });
      let previewMessage = "Đã chọn MP4. Có thể xem preview, chọn thư mục lưu rồi tạo phụ đề.";
      setMessage("Đang chuẩn bị preview video...");
      try {
        const url = await invoke<string>("create_preview_url", { inputPath: selected });
        setPreviewUrl(url);
        setMessage("Đã chọn MP4. Có thể xem preview, chọn thư mục lưu rồi tạo phụ đề.");
      } catch (err) {
        previewMessage = `Không tạo được preview video: ${String(err)}`;
        setMessage(`Không tạo được preview video: ${String(err)}`);
      }
      setMessage("Đã chọn MP4. Có thể phân tích ngay hoặc chỉnh nguồn phụ đề trước.");
      setMessage(previewMessage);
    }
  }

  async function chooseOutputDir() {
    const selected = await openDialog({
      multiple: false,
      directory: true,
    });
    if (typeof selected === "string") {
      setOutputDir(selected);
      setMessage("Đã chọn thư mục lưu. Project mới sẽ được tạo bên trong thư mục này.");
    }
  }

  async function runPipeline() {
    if (!selectedPath) {
      setMessage("Bạn cần chọn một file MP4.");
      return;
    }
    if (!outputDir) {
      setMessage("Bạn cần chọn thư mục lưu trước khi tạo phụ đề.");
      return;
    }
    setBusy(true);
    setResult(null);
    setTranslationResult(null);
    setRenderResult(null);
    setPreviewSubtitleMode("source");
    setMessage("Đang tách audio và gửi sang CapCut ASR để tạo phụ đề...");
    try {
      const data = await invoke<Phase1Result>("run_phase1", {
        inputPath: selectedPath,
        outputDir,
        options,
      });
      setResult(data);
      const count = data.fusion.segment_count;
      if (count > 0) {
        const firstSegment = data.fusion.segments[0];
        setCurrentTime(firstSegment.start);
        if (videoRef.current) {
          videoRef.current.currentTime = Math.max(0, firstSegment.start);
        }
      }
      const elapsed = data.timings?.total ? ` trong ${data.timings.total.toFixed(1)}s` : "";
      setMessage(
        count > 0
          ? `Hoàn tất phase 1${elapsed}. Đã tạo ${count} dòng phụ đề từ nguồn ${data.fusion.selected_source}.`
          : "CapCut ASR chạy xong nhưng chưa có dòng phụ đề. Kiểm tra review flags và Live Terminal.",
      );
      setHealth(data.health);
    } catch (err) {
      setMessage(`Phase 1 lỗi: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function runTranslation() {
    if (!result) {
      setMessage("Bạn cần tạo phụ đề gốc ở phase 1 trước khi dịch.");
      return;
    }
    setTranslationBusy(true);
    setRenderResult(null);
    setMessage("Đang dịch phụ đề sang tiếng Việt theo template thể loại...");
    try {
      const data = await invoke<TranslationResult>("run_phase2", {
        projectDir: result.project_dir,
        options: translationOptions,
      });
      setTranslationResult(data);
      setPreviewSubtitleMode("vi");
      if (data.segments.length > 0) {
        const firstSegment = data.segments[0];
        setCurrentTime(firstSegment.start);
        if (videoRef.current) {
          videoRef.current.currentTime = Math.max(0, firstSegment.start);
        }
      }
      const elapsed = data.timings?.total ? ` trong ${data.timings.total.toFixed(1)}s` : "";
      setMessage(`Hoàn tất dịch${elapsed}. Đã tạo ${data.segment_count} dòng phụ đề tiếng Việt.`);
    } catch (err) {
      setMessage(`Dịch phụ đề lỗi: ${String(err)}`);
    } finally {
      setTranslationBusy(false);
    }
  }

  async function runFullPipeline() {
    if (!selectedPath) {
      setMessage("Ban can chon mot file MP4.");
      return;
    }
    if (!outputDir) {
      setMessage("Ban can chon thu muc luu output.");
      return;
    }
    if (!selectedVoice) {
      setMessage("Chua co voice CapCut kha dung de doc phu de tieng Viet.");
      return;
    }

    setFullBusy(true);
    setResult(null);
    setTranslationResult(null);
    setRenderResult(null);
    setPreviewSubtitleMode("source");
    setShowSubtitlePreview(true);

    try {
      setMessage("1/3 Đang tạo phụ đề gốc bằng CapCut ASR...");
      const phase1 = await invoke<Phase1Result>("run_phase1", {
        inputPath: selectedPath,
        outputDir,
        options,
      });
      setResult(phase1);
      setHealth(phase1.health);
      if (!phase1.fusion.segment_count) {
        throw new Error("Phase 1 khong tao duoc dong phu de nao.");
      }

      setMessage("2/3 Dang dich sang tieng Viet theo genre/template da chon...");
      const phase2 = await invoke<TranslationResult>("run_phase2", {
        projectDir: phase1.project_dir,
        options: translationOptions,
      });
      setTranslationResult(phase2);
      setPreviewSubtitleMode("vi");
      if (!phase2.segment_count) {
        throw new Error("Phase 2 khong tao duoc phu de tieng Viet.");
      }
      const firstSegment = phase2.segments[0];
      if (firstSegment) {
        setCurrentTime(firstSegment.start);
        if (videoRef.current) {
          videoRef.current.currentTime = Math.max(0, firstSegment.start);
        }
      }

      setMessage("3/3 Dang tao voice CapCut va render video final...");
      const phase3 = await invoke<Phase3Result>("run_phase3", {
        projectDir: phase1.project_dir,
        inputPath: phase1.input,
        options: {
          voice: {
            voice_type: selectedVoice.voice_type,
            resource_id: selectedVoice.resource_id,
            rate: voiceRate,
            timeout_ms: 180000,
            reuse: true,
          },
          render: {
            original_volume: clamp(originalVolumePct / 100, 0, 2),
            voice_volume: clamp(voiceVolumePct / 100, 0, 2),
            preset: "veryfast",
            crf: 20,
          },
        },
      });
      setRenderResult(phase3);

      try {
        const finalUrl = await invoke<string>("create_preview_url", { inputPath: phase3.render.output_video });
        setPreviewUrl(finalUrl);
        setShowSubtitlePreview(false);
      } catch {
        // Final output is still available through the output button.
      }

      const elapsed = phase3.timings?.total ? ` (${phase3.timings.total.toFixed(1)}s render/voice)` : "";
      setMessage(`Hoan tat full pipeline${elapsed}. Final video: ${phase3.render.output_video}`);
    } catch (err) {
      setMessage(`Full pipeline loi: ${String(err)}`);
    } finally {
      setFullBusy(false);
    }
  }

  function updateRoi(key: keyof OcrRoi, value: string) {
    const parsed = Number(value);
    if (!Number.isFinite(parsed)) return;
    setOptions((prev) => ({
      ...prev,
      ocr_roi: {
        ...prev.ocr_roi,
        [key]: Math.max(0, Math.min(1, parsed)),
      },
    }));
  }

  function jumpTo(segment: Segment) {
    if (!videoRef.current) return;
    videoRef.current.currentTime = Math.max(0, segment.start);
    videoRef.current.play().catch(() => undefined);
  }

  const engineReady = Boolean(health?.ffmpeg?.available && health?.ffprobe?.available);

  return (
    <main className="app-shell">
      <header className="topbar">
        <div>
          <div className="eyebrow">Phase 1 Desktop Pipeline</div>
          <h1>Subtitle Dubbing Studio</h1>
        </div>
        <div className="top-actions">
          <button className="ghost-button" onClick={loadHealth} disabled={isWorking}>
            <RefreshCw size={16} />
            Kiểm tra engine
          </button>
          <button className="primary-button" onClick={chooseFile} disabled={isWorking}>
            <FileVideo size={18} />
            Chọn MP4
          </button>
        </div>
      </header>

      <section className="status-strip">
        <div className={`status-item ${engineReady ? "ready" : "blocked"}`}>
          {engineReady ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
          <div>
            <strong>FFmpeg</strong>
            <span>{engineReady ? "Sẵn sàng probe/extract" : "Thiếu ffmpeg hoặc ffprobe"}</span>
          </div>
        </div>
        <div className={`status-item ${health?.asr?.capcut_online ? "ready" : "warn"}`}>
          <Gauge size={18} />
          <div>
            <strong>CapCut ASR</strong>
            <span>{health?.asr?.capcut_online ? "Sẵn sàng nhận diện online" : "Thiếu thư viện kết nối CapCut"}</span>
          </div>
        </div>
      </section>

      <section className="workspace">
        <aside className="control-panel">
          <div className="panel-section">
            <div className="section-title">File đầu vào</div>
            <div className="file-box">
              <FileVideo size={22} />
              <div>
                <strong>{selectedPath ? selectedPath.split(/[\\/]/).pop() : "Chưa chọn file"}</strong>
                <span>{selectedPath || "Chỉ hỗ trợ MP4 trong giai đoạn 1"}</span>
              </div>
            </div>
          </div>

          <div className="panel-section">
            <div className="section-title">Thư mục lưu</div>
            <button className="ghost-button wide" onClick={chooseOutputDir} disabled={isWorking}>
              <FolderOpen size={16} />
              Chọn thư mục lưu
            </button>
            <div className="path-box">{outputDir || "Chưa chọn thư mục lưu output"}</div>
          </div>

          <div className="panel-section">
            <div className="section-title">Nguồn phụ đề</div>
            <label className="check-row">
              <input
                type="checkbox"
                checked={options.asr}
                onChange={(e) => setOptions((prev) => ({ ...prev, asr: e.target.checked }))}
              />
              <span>CapCut ASR từ âm thanh video</span>
            </label>
            <div className="path-box">Audio được nén thành M4A và gửi đến CapCut Auto Captions. Không dùng OCR.</div>
          </div>

          <div className="panel-section">
            <div className="section-title">Preview video</div>
            <label className="field">
              <span>Tỉ lệ khung hình preview</span>
              <select value={aspectMode} onChange={(e) => setAspectMode(e.target.value as AspectMode)}>
                <option value="auto">Auto theo video</option>
                <option value="16/9">16:9 ngang</option>
                <option value="9/16">9:16 dọc</option>
                <option value="1/1">1:1 vuông</option>
                <option value="4/5">4:5 mạng xã hội</option>
              </select>
            </label>
            <label className="field">
              <span>Ngôn ngữ gốc</span>
              <select
                value={options.source_language}
                onChange={(e) => setOptions((prev) => ({ ...prev, source_language: e.target.value }))}
              >
                <option value="auto">Tự động nhận diện</option>
                <option value="zh">Tiếng Trung</option>
                <option value="vi">Tiếng Việt</option>
                <option value="en">Tiếng Anh</option>
              </select>
            </label>
            {options.ocr && (
              <label className="field">
                <span>OCR FPS</span>
                <input
                  type="number"
                  min="0.25"
                  max="4"
                  step="0.25"
                  value={options.ocr_fps}
                  onChange={(e) => {
                    const value = Number(e.target.value);
                    setOptions((prev) => ({ ...prev, ocr_fps: Number.isFinite(value) ? Math.max(0.25, Math.min(4, value)) : 1 }));
                  }}
                />
                <em className="field-hint">{ocrFpsNote}</em>
              </label>
            )}
            <label className="check-row">
              <input
                type="checkbox"
                checked={showSubtitlePreview}
                onChange={(e) => setShowSubtitlePreview(e.target.checked)}
              />
              <span>Hiển thị phụ đề trên preview</span>
            </label>
            {options.ocr && (
              <div className="roi-grid">
                {(["x", "y", "width", "height"] as Array<keyof OcrRoi>).map((key) => (
                  <label className="field compact" key={key}>
                    <span>{key}</span>
                    <input
                      type="number"
                      min="0"
                      max="1"
                      step="0.01"
                      value={options.ocr_roi[key]}
                      onChange={(e) => updateRoi(key, e.target.value)}
                    />
                  </label>
                ))}
              </div>
            )}
          </div>

          <button className="run-button" onClick={runPipeline} disabled={isWorking || !selectedPath || !outputDir}>
            {busy ? <Loader2 className="spin" size={18} /> : <Play size={18} />}
            Tạo phụ đề gốc
          </button>

          <div className={`message ${isWorking ? "working" : result ? "done" : ""}`}>{message}</div>

          <div className="panel-section translation-panel">
              <div className="section-title">Giai đoạn 2 - Dịch tiếng Việt</div>
              <label className="field">
                <span>Thể loại</span>
                <select
                  value={translationOptions.genre}
                  onChange={(e) => setTranslationOptions((prev) => ({ ...prev, genre: e.target.value }))}
                >
                  {genreOptions.map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>Phong cách dịch</span>
                <select
                  value={translationOptions.style}
                  onChange={(e) => setTranslationOptions((prev) => ({ ...prev, style: e.target.value as TranslationOptions["style"] }))}
                >
                  <option value="balanced">Cân bằng</option>
                  <option value="literal">Sát nghĩa</option>
                  <option value="natural">Tự nhiên</option>
                  <option value="voice_short">Rút gọn cho voice</option>
                </select>
              </label>
              <label className="field">
                <span>Provider</span>
                <select
                  value={translationOptions.provider}
                  onChange={(e) => {
                    const next = e.target.value as TranslationOptions["provider"];
                    setTranslationOptions((prev) => {
                      let model = prev.model;
                      let endpoint = prev.endpoint;
                      if (next === "pollinations") {
                        const known = POLLINATIONS_MODELS.some((m) => m.value === prev.model);
                        if (!known) model = "openai-fast";
                        endpoint = "https://gen.pollinations.ai/v1/chat/completions";
                      } else if (next === "openai_compatible") {
                        if (!prev.model || POLLINATIONS_MODELS.some((m) => m.value === prev.model)) {
                          model = "gpt-4o-mini";
                        }
                        if (!prev.endpoint || prev.endpoint.includes("pollinations.ai")) {
                          endpoint = "https://api.openai.com/v1/chat/completions";
                        }
                      }
                      return { ...prev, provider: next, model, endpoint };
                    });
                  }}
                >
                  <option value="mock">Mock offline để test luồng</option>
                  <option value="openai_compatible">OpenAI-compatible API</option>
                  <option value="pollinations">Pollinations - GPT-5.4 Nano</option>
                </select>
              </label>
              {translationOptions.provider === "openai_compatible" && (
                <>
                  <label className="field">
                    <span>Endpoint</span>
                    <input
                      value={translationOptions.endpoint}
                      onChange={(e) => setTranslationOptions((prev) => ({ ...prev, endpoint: e.target.value }))}
                    />
                  </label>
                  <label className="field">
                    <span>Model</span>
                    <input
                      value={translationOptions.model}
                      onChange={(e) => setTranslationOptions((prev) => ({ ...prev, model: e.target.value }))}
                    />
                  </label>
                  <label className="field">
                    <span>API key</span>
                    <input
                      type="password"
                      value={translationOptions.api_key}
                      onChange={(e) => setTranslationOptions((prev) => ({ ...prev, api_key: e.target.value }))}
                    />
                  </label>
                </>
              )}
              {translationOptions.provider === "pollinations" && (
                <>
                  <div className="provider-note">
                    Endpoint: gen.pollinations.ai/v1/chat/completions · Lấy API key tại enter.pollinations.ai
                  </div>
                  <label className="field">
                    <span>Model Pollinations</span>
                    <select
                      value={translationOptions.model || "openai-fast"}
                      onChange={(e) => setTranslationOptions((prev) => ({ ...prev, model: e.target.value }))}
                    >
                      {POLLINATIONS_MODELS.map((m) => (
                        <option key={m.value} value={m.value}>{m.label}</option>
                      ))}
                    </select>
                    <em className="field-hint">openai-fast = GPT-5 Nano (mặc định, nhanh nhất). Đổi model khác nếu cần chất lượng cao hơn.</em>
                  </label>
                  <label className="field">
                    <span>Pollinations API key</span>
                    <input
                      type="password"
                      placeholder="sk_..."
                      value={translationOptions.api_key}
                      onChange={(e) => setTranslationOptions((prev) => ({ ...prev, api_key: e.target.value }))}
                    />
                    <em className="field-hint">Có thể để trống nếu đã set env POLLINATIONS_KEY.</em>
                  </label>
                </>
              )}
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={translationOptions.create_voice_text}
                  onChange={(e) => setTranslationOptions((prev) => ({ ...prev, create_voice_text: e.target.checked }))}
                />
                <span>Tạo vi_voice_text cho TTS</span>
              </label>
              <div className="phase-split" />
              <div className="section-title">Giai đoạn 3 - Voice CapCut và render</div>
              <label className="field">
                <span>Voice CapCut</span>
                <select
                  value={selectedVoiceKey}
                  onChange={(e) => setSelectedVoiceKey(e.target.value)}
                  disabled={!capcutVoices.length}
                >
                  {capcutVoices.map((voice) => (
                    <option key={capcutVoiceKey(voice)} value={capcutVoiceKey(voice)}>
                      {capcutVoiceLabel(voice)}
                    </option>
                  ))}
                </select>
                <em className="field-hint">
                  {capcutVoices.length ? `${capcutVoices.length} voice usable local` : "Khong tai duoc danh sach voice CapCut usable."}
                </em>
              </label>
              <div className="two-col">
                <label className="field">
                  <span>Tốc độ đọc</span>
                  <select value={voiceRate} onChange={(e) => setVoiceRate(e.target.value)}>
                    <option value="0.85">0.85x</option>
                    <option value="0.9">0.9x</option>
                    <option value="1">1.0x</option>
                    <option value="1.08">1.08x</option>
                    <option value="1.15">1.15x</option>
                  </select>
                </label>
                <label className="field">
                  <span>Âm gốc %</span>
                  <input
                    type="number"
                    min="0"
                    max="200"
                    step="5"
                    value={originalVolumePct}
                    onChange={(e) => setOriginalVolumePct(clamp(Number(e.target.value) || 0, 0, 200))}
                  />
                </label>
              </div>
              <label className="field">
                <span>Âm voice CapCut %</span>
                <input
                  type="range"
                  min="0"
                  max="200"
                  step="5"
                  value={voiceVolumePct}
                  onChange={(e) => setVoiceVolumePct(clamp(Number(e.target.value) || 0, 0, 200))}
                />
                <em className="field-hint">{voiceVolumePct}% voice mới · {originalVolumePct}% âm gốc</em>
              </label>
              <button
                className="run-button full-run-button"
                onClick={runFullPipeline}
                disabled={isWorking || !selectedPath || !outputDir || !selectedVoice}
              >
                {fullBusy ? <Loader2 className="spin" size={18} /> : <Play size={18} />}
                Submit full pipeline
              </button>
              <button className="run-button" onClick={runTranslation} disabled={isWorking || !result?.fusion.segment_count}>
                {translationBusy ? <Loader2 className="spin" size={18} /> : <Subtitles size={18} />}
                Dịch sang tiếng Việt
              </button>
              <div className="subtitle-toggle">
                <button
                  className={previewSubtitleMode === "source" ? "active" : ""}
                  onClick={() => setPreviewSubtitleMode("source")}
                  type="button"
                >
                  Gốc
                </button>
                <button
                  className={previewSubtitleMode === "vi" ? "active" : ""}
                  disabled={!translationResult}
                  onClick={() => setPreviewSubtitleMode("vi")}
                  type="button"
                >
                  Tiếng Việt
                </button>
              </div>
              {translationResult && (
                <>
                  <button className="ghost-button wide" onClick={() => openPath(translationResult.outputs.vi_srt)}>
                    <Subtitles size={16} />
                    Mở SRT Việt
                  </button>
                  <button className="ghost-button wide" onClick={() => openPath(translationResult.outputs.vi_voice_txt)}>
                    <Subtitles size={16} />
                    Mở voice text
                  </button>
                </>
              )}
              {renderResult && (
                <>
                  <button className="ghost-button wide" onClick={() => openPath(renderResult.render.output_video)}>
                    <FileVideo size={16} />
                    Mở video final
                  </button>
                  {renderResult.voice_manifest && (
                    <button className="ghost-button wide" onClick={() => openPath(renderResult.voice_manifest || "")}>
                      <Subtitles size={16} />
                      Mở voice manifest
                    </button>
                  )}
                </>
              )}
            </div>

          {result && (
            <div className="panel-section outputs">
              <div className="section-title">Output</div>
              <button className="ghost-button wide" onClick={() => openPath(result.project_dir)}>
                <FolderOpen size={16} />
                Mở project folder
              </button>
              <button className="ghost-button wide" onClick={() => openPath(result.outputs.source_srt)}>
                <Subtitles size={16} />
                Mở SRT
              </button>
            </div>
          )}
        </aside>

        <section className="main-panel">
          <div className="preview-card">
            <div className="preview-head">
              <div>
                <strong>Preview video</strong>
                <span>{previewSubtitleMode === "vi" && translationResult ? "Overlay phụ đề tiếng Việt theo timeline" : "Overlay hiển thị dòng fused theo timeline"}</span>
              </div>
              {translationResult && previewSubtitleMode === "vi" ? <span className="pill ok">VI</span> : result && <span className="pill ok">{result.fusion.selected_source}</span>}
            </div>
            <div className="video-stage">
              {previewUrl ? (
                <div ref={frameRef} className="video-frame" style={{ aspectRatio: previewAspect }}>
                  <video
                    ref={videoRef}
                    src={previewUrl}
                    controls
                    preload="metadata"
                    onLoadedMetadata={(e) => {
                      const video = e.currentTarget;
                      if (video.videoWidth && video.videoHeight) {
                        setVideoNatural({ width: video.videoWidth, height: video.videoHeight });
                      }
                    }}
                    onError={() => {
                      setMessage("Không load được preview video. Thử chọn lại MP4 hoặc kiểm tra codec video.");
                    }}
                    onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                  />
                  {options.ocr && (
                    <div
                      className="ocr-roi"
                      style={{
                        left: `${options.ocr_roi.x * 100}%`,
                        top: `${options.ocr_roi.y * 100}%`,
                        width: `${options.ocr_roi.width * 100}%`,
                        height: `${options.ocr_roi.height * 100}%`,
                      }}
                    >
                      {(["nw", "ne", "sw", "se"] as RoiResizeHandle[]).map((handle) => (
                        <button
                          aria-label={`Resize OCR ${handle}`}
                          className={`roi-handle ${handle}`}
                          key={handle}
                          onPointerDown={(event) => {
                            event.preventDefault();
                            event.stopPropagation();
                            roiResizeRef.current = handle;
                            event.currentTarget.setPointerCapture(event.pointerId);
                          }}
                          type="button"
                        />
                      ))}
                    </div>
                  )}
                  {showSubtitlePreview && displayedSubtitle && (
                    <div
                      className="subtitle-overlay"
                      style={{
                        left: `${subtitleBox.x * 100}%`,
                        top: `${subtitleBox.y * 100}%`,
                        width: `${subtitleBox.width * 100}%`,
                      }}
                    >
                      {displayedSubtitle.text}
                    </div>
                  )}
                </div>
              ) : (
                <div className="empty-preview">Chọn MP4 để xem preview.</div>
              )}
            </div>
          </div>

          <div className="result-grid">
            <div className="metric-card">
              <span>Duration</span>
              <strong>{result ? formatSeconds(result.metadata.duration) : "-"}</strong>
            </div>
            <div className="metric-card">
              <span>Resolution</span>
              <strong>{result?.metadata.width ? `${result.metadata.width}x${result.metadata.height}` : "-"}</strong>
            </div>
            <div className="metric-card">
              <span>Size</span>
              <strong>{result ? formatBytes(result.metadata.size) : "-"}</strong>
            </div>
            <div className="metric-card">
              <span>Segments</span>
              <strong>{result?.fusion.segment_count ?? "-"}</strong>
            </div>
          </div>

          <div className="sources-row">
            {(["asr"] as const).map((key) => {
              const source = result?.sources[key];
              return (
                <div className="source-card" key={key}>
                  <div>
                    <strong>{key.toUpperCase()}</strong>
                    <span>{source?.reason || `${source?.segments?.length || 0} dòng`}</span>
                  </div>
                  <StatusPill status={source?.status || "pending"} />
                </div>
              );
            })}
          </div>

          <section className="table-card">
            <div className="table-head">
              <strong>{previewSubtitleMode === "vi" && translationResult ? "Vietnamese subtitle timeline" : "Fused subtitle timeline"}</strong>
              <span>{segments.length} dòng</span>
            </div>
            <div className="subtitle-table">
              {segments.length === 0 ? (
                <div className="empty-table">
                  Chưa có dòng phụ đề. Hãy kiểm tra kết nối mạng và log CapCut ASR.
                </div>
              ) : (
                segments.map((item) => (
                  <button className="subtitle-row" key={`${item.id}-${item.start}`} onClick={() => jumpTo(item)}>
                    <span className="row-index">{item.id}</span>
                    <span className="row-time">
                      {formatSeconds(item.start)} - {formatSeconds(item.end)}
                    </span>
                    <span className="row-source">{item.source}</span>
                    <span className="row-text">{item.text}</span>
                  </button>
                ))
              )}
            </div>
          </section>

          {result?.review_flags?.length ? (
            <section className="flags-card">
              <strong>Review flags</strong>
              {result.review_flags.map((flag, index) => (
                <div className="flag-row" key={`${flag.code}-${index}`}>
                  <AlertTriangle size={15} />
                  <span>{flag.source ? `${flag.source}: ` : ""}{flag.code}</span>
                  <em>{flag.message}</em>
                </div>
              ))}
            </section>
          ) : null}

          <section className="live-terminal-card">
            <div className="live-terminal-head">
              <strong>Live Terminal</strong>
              <span className="terminal-count">{terminalLines.length} dòng</span>
              <div className="terminal-actions">
                <button type="button" onClick={() => setTerminalLines([])}>Xoá log</button>
                <button type="button" onClick={() => setShowTerminal((v) => !v)}>
                  {showTerminal ? "Ẩn" : "Hiện"}
                </button>
              </div>
            </div>
            {showTerminal && (
              <div className="live-terminal-body" ref={terminalRef}>
                {terminalLines.length === 0 ? (
                  <div className="terminal-empty">Chưa có log. Khi bấm "Dịch sang tiếng Việt" hoặc chạy full pipeline, tiến trình Python sẽ hiển thị ở đây theo thời gian thực.</div>
                ) : (
                  terminalLines.map((line, i) => (
                    <div key={i} className="terminal-line">{line}</div>
                  ))
                )}
              </div>
            )}
          </section>
        </section>
      </section>
    </main>
  );
}

export default App;
