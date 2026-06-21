use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::hash::{Hash, Hasher};
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{Emitter, Manager};

#[derive(Debug, Deserialize, Serialize, Clone)]
struct OcrRoi {
    x: f64,
    y: f64,
    width: f64,
    height: f64,
}

#[derive(Debug, Deserialize, Serialize, Clone)]
struct Phase1Options {
    embedded: bool,
    ocr: bool,
    asr: bool,
    asr_engine: Option<String>,
    source_language: String,
    ocr_fps: Option<f64>,
    ocr_roi: OcrRoi,
}

#[derive(Default)]
struct PreviewInner {
    port: Option<u16>,
    files: HashMap<String, PathBuf>,
}

#[derive(Default)]
struct PreviewState {
    inner: Arc<Mutex<PreviewInner>>,
}

fn python_exe_path() -> PathBuf {
    if let Ok(value) = std::env::var("SUBTITLE_STUDIO_PYTHON") {
        return PathBuf::from(value);
    }

    let dev_python = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(|root| {
            if cfg!(windows) {
                root.join(".venv-phase1").join("Scripts").join("python.exe")
            } else {
                root.join(".venv-phase1").join("bin").join("python")
            }
        });
    if let Some(path) = dev_python {
        if path.exists() {
            return path;
        }
    }

    PathBuf::from("python")
}

fn preview_token(path: &str) -> String {
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    path.hash(&mut hasher);
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or_default()
        .hash(&mut hasher);
    format!("{:016x}", hasher.finish())
}

fn parse_range(header: &str, len: u64) -> Option<(u64, u64)> {
    let range = header.trim().strip_prefix("bytes=")?;
    let (start_raw, end_raw) = range.split_once('-')?;
    if start_raw.is_empty() {
        let suffix = end_raw.parse::<u64>().ok()?;
        if suffix == 0 {
            return None;
        }
        let start = len.saturating_sub(suffix);
        return Some((start, len.saturating_sub(1)));
    }
    let start = start_raw.parse::<u64>().ok()?;
    let end = if end_raw.is_empty() {
        len.saturating_sub(1)
    } else {
        end_raw.parse::<u64>().ok()?.min(len.saturating_sub(1))
    };
    if start > end || start >= len {
        None
    } else {
        Some((start, end))
    }
}

fn write_response(mut stream: TcpStream, status: &str, headers: Vec<(&str, String)>, body: &[u8]) {
    let mut response = format!("HTTP/1.1 {status}\r\n");
    for (name, value) in headers {
        response.push_str(name);
        response.push_str(": ");
        response.push_str(&value);
        response.push_str("\r\n");
    }
    response.push_str("\r\n");
    let _ = stream.write_all(response.as_bytes());
    let _ = stream.write_all(body);
}

fn handle_preview_client(mut stream: TcpStream, state: Arc<Mutex<PreviewInner>>) {
    let mut buffer = [0_u8; 8192];
    let read = match stream.read(&mut buffer) {
        Ok(size) if size > 0 => size,
        _ => return,
    };
    let request = String::from_utf8_lossy(&buffer[..read]);
    let mut lines = request.lines();
    let Some(first_line) = lines.next() else {
        return;
    };
    let parts: Vec<&str> = first_line.split_whitespace().collect();
    if parts.len() < 2 || (parts[0] != "GET" && parts[0] != "HEAD") {
        write_response(
            stream,
            "405 Method Not Allowed",
            vec![("Content-Length", "0".to_string())],
            &[],
        );
        return;
    }
    let token = parts[1]
        .trim_start_matches("/preview/")
        .split('?')
        .next()
        .unwrap_or("")
        .to_string();
    if token.is_empty() || token.contains('/') || token.contains('\\') {
        write_response(
            stream,
            "404 Not Found",
            vec![("Content-Length", "0".to_string())],
            &[],
        );
        return;
    }

    let range_header = request
        .lines()
        .find_map(|line| line.strip_prefix("Range:").or_else(|| line.strip_prefix("range:")))
        .map(str::trim)
        .map(str::to_string);

    let file_path = {
        let guard = match state.lock() {
            Ok(guard) => guard,
            Err(_) => return,
        };
        guard.files.get(&token).cloned()
    };
    let Some(file_path) = file_path else {
        write_response(
            stream,
            "404 Not Found",
            vec![("Content-Length", "0".to_string())],
            &[],
        );
        return;
    };

    let mut file = match fs::File::open(&file_path) {
        Ok(file) => file,
        Err(_) => {
            write_response(
                stream,
                "404 Not Found",
                vec![("Content-Length", "0".to_string())],
                &[],
            );
            return;
        }
    };
    let len = match file.metadata().map(|m| m.len()) {
        Ok(len) if len > 0 => len,
        _ => {
            write_response(
                stream,
                "416 Range Not Satisfiable",
                vec![("Content-Length", "0".to_string())],
                &[],
            );
            return;
        }
    };

    let (status, start, end) = if let Some(range) = range_header.and_then(|h| parse_range(&h, len)) {
        ("206 Partial Content", range.0, range.1)
    } else {
        ("200 OK", 0, len - 1)
    };
    let content_len = end - start + 1;
    if file.seek(SeekFrom::Start(start)).is_err() {
        return;
    }

    let mut headers = vec![
        ("Content-Type", "video/mp4".to_string()),
        ("Accept-Ranges", "bytes".to_string()),
        ("Content-Length", content_len.to_string()),
        ("Connection", "close".to_string()),
        ("Access-Control-Allow-Origin", "*".to_string()),
    ];
    if status.starts_with("206") {
        headers.push(("Content-Range", format!("bytes {start}-{end}/{len}")));
    }

    let mut response = format!("HTTP/1.1 {status}\r\n");
    for (name, value) in headers {
        response.push_str(name);
        response.push_str(": ");
        response.push_str(&value);
        response.push_str("\r\n");
    }
    response.push_str("\r\n");
    if stream.write_all(response.as_bytes()).is_err() || parts[0] == "HEAD" {
        return;
    }

    let mut remaining = content_len;
    let mut chunk = [0_u8; 64 * 1024];
    while remaining > 0 {
        let to_read = chunk.len().min(remaining as usize);
        let Ok(size) = file.read(&mut chunk[..to_read]) else {
            break;
        };
        if size == 0 {
            break;
        }
        if stream.write_all(&chunk[..size]).is_err() {
            break;
        }
        remaining -= size as u64;
    }
}

fn ensure_preview_server(state: &PreviewState) -> Result<u16, String> {
    if let Ok(guard) = state.inner.lock() {
        if let Some(port) = guard.port {
            return Ok(port);
        }
    }

    let listener = TcpListener::bind("127.0.0.1:0").map_err(|err| format!("Cannot bind preview server: {err}"))?;
    let port = listener
        .local_addr()
        .map_err(|err| format!("Cannot read preview server port: {err}"))?
        .port();

    {
        let mut guard = state.inner.lock().map_err(|_| "Preview state is poisoned".to_string())?;
        if let Some(existing) = guard.port {
            return Ok(existing);
        }
        guard.port = Some(port);
    }

    let shared = state.inner.clone();
    thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let shared_for_client = shared.clone();
            thread::spawn(move || handle_preview_client(stream, shared_for_client));
        }
    });

    Ok(port)
}

fn python_core_dir(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let dev_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .ok_or_else(|| "Cannot resolve project root".to_string())?
        .join("python_core");
    if dev_dir.exists() {
        return Ok(dev_dir);
    }

    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|err| format!("Cannot resolve resource dir: {err}"))?
        .join("python_core");
    if resource_dir.exists() {
        return Ok(resource_dir);
    }

    Err("Python core folder was not found".to_string())
}

fn core_binary_path(app: &tauri::AppHandle) -> Option<PathBuf> {
    let file_name = if cfg!(windows) {
        "pipeline_phase1.exe"
    } else {
        "pipeline_phase1"
    };

    let dev_path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("binaries")
        .join(file_name);
    if dev_path.exists() {
        return Some(dev_path);
    }

    if let Ok(resource_dir) = app.path().resource_dir() {
        let resource_path = resource_dir.join("binaries").join(file_name);
        if resource_path.exists() {
            return Some(resource_path);
        }
    }

    None
}

fn app_project_root(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_data_dir()
        .map_err(|err| format!("Cannot resolve app data dir: {err}"))?
        .join("projects");
    fs::create_dir_all(&dir).map_err(|err| format!("Cannot create project dir: {err}"))?;
    Ok(dir)
}

fn selected_project_root(output_dir: Option<String>, app: &tauri::AppHandle) -> Result<PathBuf, String> {
    if let Some(value) = output_dir {
        let trimmed = value.trim();
        if !trimmed.is_empty() {
            let dir = PathBuf::from(trimmed);
            fs::create_dir_all(&dir).map_err(|err| format!("Cannot create selected output dir: {err}"))?;
            return Ok(dir);
        }
    }
    app_project_root(app)
}

fn run_command_json(program: PathBuf, args: Vec<String>) -> Result<Value, String> {
    let output = Command::new(program)
        .args(args)
        .env("PYTHONIOENCODING", "utf-8")
        .output()
        .map_err(|err| format!("Cannot start processing core: {err}"))?;

    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();

    if !output.status.success() {
        let detail = if stderr.is_empty() { stdout } else { stderr };
        return Err(format!("Python core failed: {detail}"));
    }

    serde_json::from_str(&stdout).map_err(|err| {
        format!(
            "Python core returned invalid JSON: {err}. Raw output: {}",
            stdout.chars().take(500).collect::<String>()
        )
    })
}

#[derive(Clone, Serialize)]
struct PhaseLogPayload {
    phase: String,
    line: String,
}

fn run_command_json_streaming(
    app: &tauri::AppHandle,
    program: PathBuf,
    args: Vec<String>,
    phase: &str,
) -> Result<Value, String> {
    let mut child = Command::new(program)
        .args(args)
        .env("PYTHONIOENCODING", "utf-8")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| format!("Cannot start processing core: {err}"))?;

    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| "Failed to capture stderr".to_string())?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "Failed to capture stdout".to_string())?;

    let app_for_stderr = app.clone();
    let phase_for_stderr = phase.to_string();
    let stderr_buffer = Arc::new(Mutex::new(String::new()));
    let stderr_buffer_thread = Arc::clone(&stderr_buffer);
    let stderr_handle = thread::spawn(move || {
        let reader = BufReader::new(stderr);
        for line in reader.lines().flatten() {
            if let Ok(mut buf) = stderr_buffer_thread.lock() {
                buf.push_str(&line);
                buf.push('\n');
            }
            let _ = app_for_stderr.emit(
                "phase-log",
                PhaseLogPayload {
                    phase: phase_for_stderr.clone(),
                    line,
                },
            );
        }
    });

    let stdout_buffer = Arc::new(Mutex::new(String::new()));
    let stdout_buffer_thread = Arc::clone(&stdout_buffer);
    let stdout_handle = thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut buf = String::new();
        let _ = reader.read_to_string(&mut buf);
        if let Ok(mut sink) = stdout_buffer_thread.lock() {
            sink.push_str(&buf);
        }
    });

    let status = child
        .wait()
        .map_err(|err| format!("Cannot wait for processing core: {err}"))?;
    let _ = stderr_handle.join();
    let _ = stdout_handle.join();

    let stdout_text = stdout_buffer
        .lock()
        .map(|s| s.trim().to_string())
        .unwrap_or_default();
    let stderr_text = stderr_buffer
        .lock()
        .map(|s| s.trim().to_string())
        .unwrap_or_default();

    if !status.success() {
        let detail = if stderr_text.is_empty() {
            stdout_text
        } else {
            stderr_text
        };
        return Err(format!("Python core failed: {detail}"));
    }

    serde_json::from_str(&stdout_text).map_err(|err| {
        format!(
            "Python core returned invalid JSON: {err}. Raw output: {}",
            stdout_text.chars().take(500).collect::<String>()
        )
    })
}

#[tauri::command]
async fn get_engine_health(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        if let Some(binary) = core_binary_path(&app) {
            return run_command_json(binary, vec!["--health".to_string()]);
        }

        let script = python_core_dir(&app)?.join("pipeline_phase1.py");
        run_command_json(
            python_exe_path(),
            vec![script.to_string_lossy().to_string(), "--health".to_string()],
        )
    })
    .await
    .map_err(|err| format!("Health task failed: {err}"))?
}

#[tauri::command]
async fn run_phase1(
    app: tauri::AppHandle,
    input_path: String,
    output_dir: Option<String>,
    options: Phase1Options,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let project_root = selected_project_root(output_dir, &app)?;
        let options_json = serde_json::to_string(&options)
            .map_err(|err| format!("Cannot serialize options: {err}"))?;

        let args = vec![
            "--input".to_string(),
            input_path,
            "--project-root".to_string(),
            project_root.to_string_lossy().to_string(),
            "--options-json".to_string(),
            options_json,
        ];

        if let Some(binary) = core_binary_path(&app) {
            return run_command_json_streaming(&app, binary, args, "phase1");
        }

        let script = python_core_dir(&app)?.join("pipeline_phase1.py");
        let mut python_args = vec![script.to_string_lossy().to_string()];
        python_args.extend(args);
        run_command_json_streaming(&app, python_exe_path(), python_args, "phase1")
    })
    .await
    .map_err(|err| format!("Phase 1 task failed: {err}"))?
}

#[tauri::command]
async fn run_phase2(
    app: tauri::AppHandle,
    project_dir: String,
    options: Value,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dir = PathBuf::from(project_dir.trim());
        if !dir.exists() {
            return Err("Project folder does not exist".to_string());
        }
        let options_json = serde_json::to_string(&options)
            .map_err(|err| format!("Cannot serialize translation options: {err}"))?;
        let script = python_core_dir(&app)?.join("translation_phase2.py");
        run_command_json_streaming(
            &app,
            python_exe_path(),
            vec![
                script.to_string_lossy().to_string(),
                "--project-dir".to_string(),
                dir.to_string_lossy().to_string(),
                "--options-json".to_string(),
                options_json,
            ],
            "phase2",
        )
    })
    .await
    .map_err(|err| format!("Phase 2 task failed: {err}"))?
}

#[tauri::command]
async fn get_capcut_voices(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dev_file = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .ok_or_else(|| "Cannot resolve project root".to_string())?
            .join("data")
            .join("capcut-voices.usable.json");
        let file = if dev_file.exists() {
            dev_file
        } else {
            app.path()
                .resource_dir()
                .map_err(|err| format!("Cannot resolve resource dir: {err}"))?
                .join("data")
                .join("capcut-voices.usable.json")
        };
        let raw = fs::read_to_string(&file).map_err(|err| format!("Cannot read CapCut voices: {err}"))?;
        serde_json::from_str(&raw).map_err(|err| format!("Invalid CapCut voices JSON: {err}"))
    })
    .await
    .map_err(|err| format!("Voice load task failed: {err}"))?
}

#[tauri::command]
async fn run_phase3(
    app: tauri::AppHandle,
    project_dir: String,
    input_path: String,
    options: Value,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dir = PathBuf::from(project_dir.trim());
        if !dir.exists() {
            return Err("Project folder does not exist".to_string());
        }
        let input = PathBuf::from(input_path.trim());
        if !input.exists() {
            return Err("Input video does not exist".to_string());
        }
        let options_json = serde_json::to_string(&options)
            .map_err(|err| format!("Cannot serialize phase 3 options: {err}"))?;
        let script = python_core_dir(&app)?.join("voice_render_phase3.py");
        run_command_json(
            python_exe_path(),
            vec![
                script.to_string_lossy().to_string(),
                "--project-dir".to_string(),
                dir.to_string_lossy().to_string(),
                "--input".to_string(),
                input.to_string_lossy().to_string(),
                "--options-json".to_string(),
                options_json,
            ],
        )
    })
    .await
    .map_err(|err| format!("Phase 3 task failed: {err}"))?
}

#[tauri::command]
async fn create_preview_url(input_path: String, state: tauri::State<'_, PreviewState>) -> Result<String, String> {
    let path = PathBuf::from(input_path.trim());
    if !path.exists() {
        return Err("MP4 file does not exist".to_string());
    }
    if path.extension().and_then(|value| value.to_str()).map(|value| value.to_lowercase()) != Some("mp4".to_string()) {
        return Err("Preview currently accepts .mp4 files only".to_string());
    }

    let port = ensure_preview_server(&state)?;
    let token = preview_token(&path.to_string_lossy());
    {
        let mut guard = state.inner.lock().map_err(|_| "Preview state is poisoned".to_string())?;
        guard.files.insert(token.clone(), path);
    }
    Ok(format!("http://127.0.0.1:{port}/preview/{token}"))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(PreviewState::default())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![get_engine_health, run_phase1, run_phase2, run_phase3, get_capcut_voices, create_preview_url])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
