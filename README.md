# Subtitle Dubbing Studio

Desktop app Tauri cho pipeline video Trung/Việt. Giai đoạn 1 mặc định dùng CapCut Auto Captions:

```text
MP4 -> tách AAC/M4A -> CapCut ASR (Auto language) -> SRT/TXT/JSON
```

## Chạy dev

```powershell
npm.cmd install
npm.cmd run tauri dev
```

Sau khi cài engine phase 1, nên chạy bằng:

```bat
start-desktop.cmd
```

Script này tự trỏ `SUBTITLE_STUDIO_PYTHON` về `.venv-phase1\Scripts\python.exe`.

## Giai đoạn 1 đã có

- Chọn file `.mp4` bằng Tauri dialog.
- Chọn thư mục lưu output trước khi tạo phụ đề.
- Preview video trong app.
- Chọn tỉ lệ preview: Auto, 16:9, 9:16, 1:1, 4:5.
- Overlay dòng phụ đề fused theo timeline.
- CapCut ASR nhận diện ngôn ngữ nguồn tự động.
- Audio gửi lên CapCut được nén mono AAC 44.1 kHz, 96 kbps để giảm thời gian upload.
- Python core tạo project folder, copy video gốc, chạy `ffprobe`, tách audio và xuất:

```text
metadata/probe.json
audio/capcut_asr.m4a
subtitles/zh_asr_raw.json
subtitles/zh_fused.json
subtitles/source_original.srt
subtitles/source_original.txt
subtitles/review_flags.json
```

## Engine hiện tại

FFmpeg/FFprobe và kết nối Internet là bắt buộc. CapCut ASR dùng giao thức upload VOD và `common_task`; không cần cài model Whisper cục bộ.

Tạo/cài lại venv phase 1:

```powershell
py -3.12 -m venv .venv-phase1
.\.venv-phase1\Scripts\python.exe -m pip install --upgrade pip setuptools wheel
.\.venv-phase1\Scripts\python.exe -m pip install -r python_core\requirements.txt
```

## Bảo mật Python core

Dev mode chạy trực tiếp `python_core/pipeline_phase1.py` để dễ debug. Release nên compile Python core bằng Nuitka, không ship source `.py` thô.

Gợi ý build Windows:

```powershell
python -m pip install nuitka ordered-set zstandard
python -m nuitka --standalone --onefile `
  --output-dir src-tauri\binaries `
  --output-filename pipeline_phase1.exe `
  python_core\pipeline_phase1.py
```

Không có chống dịch ngược tuyệt đối. Release nên kết hợp Nuitka, ký số app, license/device activation, checksum model và không ghi token/API key vào log.

## Test CLI nhanh

```powershell
python python_core\pipeline_phase1.py --health
python python_core\pipeline_phase1.py --input test_assets\sample_embedded.mp4 --project-root test_runs
```

This template should help get you started developing with Tauri, React and Typescript in Vite.

## Recommended IDE Setup

- [VS Code](https://code.visualstudio.com/) + [Tauri](https://marketplace.visualstudio.com/items?itemName=tauri-apps.tauri-vscode) + [rust-analyzer](https://marketplace.visualstudio.com/items?itemName=rust-lang.rust-analyzer)
