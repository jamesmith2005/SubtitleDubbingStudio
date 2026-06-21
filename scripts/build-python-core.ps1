param(
  [string]$Python = "python",
  [string]$OutputDir = "src-tauri\binaries"
)

$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

& $Python -m pip install nuitka ordered-set zstandard

& $Python -m nuitka `
  --standalone `
  --onefile `
  --assume-yes-for-downloads `
  --output-dir $OutputDir `
  --output-filename "pipeline_phase1.exe" `
  "python_core\pipeline_phase1.py"

Write-Host "Python core built at $OutputDir\pipeline_phase1.exe"
