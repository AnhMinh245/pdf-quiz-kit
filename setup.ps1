<#
.SYNOPSIS
    One-command setup for doc_kit in any project.
    Creates a single virtual environment (doc_kit\.venv), installs core PDF + Excel
    dependencies (plus optional offline OCR / Vision LLM), initializes config.json,
    and builds the initial PDF FTS5 search index + Markdown cache.
.PARAMETER WithOCR
    Install local offline OCR (RapidOCR + OpenCV anti-moire/glare + Pillow/HEIC).
.PARAMETER WithLLM
    Install optional Vision LLM SDKs (google-genai, openai).
.PARAMETER AiGuide
    Optional AI guide filename to generate in project root (e.g. CLAUDE.md or AGENTS.md).
.PARAMETER Recursive
    Scan subdirectories for PDFs when building the initial index.
.EXAMPLE
    .\doc_kit\setup.ps1
    .\doc_kit\setup.ps1 -WithOCR -AiGuide CLAUDE.md
#>
param(
    [switch]$WithOCR,
    [switch]$WithLLM,
    [string]$AiGuide = "",
    [switch]$Recursive
)

$ErrorActionPreference = "Stop"
$ToolDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvDir = Join-Path $ToolDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$CliScript = Join-Path $ToolDir "doc_kit.py"

function Invoke-Checked {
    param([string]$Exe, [string[]]$CmdArgs)
    & $Exe @CmdArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Exe $($CmdArgs -join ' ')"
    }
}

if (-not (Test-Path $VenvPython)) {
    Write-Host "[1/4] Creating virtual environment at $VenvDir ..." -ForegroundColor Cyan
    Invoke-Checked "python" @("-m", "venv", $VenvDir)
} else {
    Write-Host "[1/4] Virtual environment already exists at $VenvDir" -ForegroundColor Green
}

Write-Host "[2/4] Installing core dependencies (PyMuPDF + openpyxl) ..." -ForegroundColor Cyan
Invoke-Checked $VenvPython @("-m", "pip", "install", "-r", (Join-Path $ToolDir "requirements.txt"))

if ($WithOCR) {
    Write-Host "[Bonus] Installing offline OCR stack (RapidOCR + OpenCV + Pillow/HEIC) ..." -ForegroundColor Cyan
    Invoke-Checked $VenvPython @("-m", "pip", "install", "-r", (Join-Path $ToolDir "requirements-ocr.txt"))
}

if ($WithLLM) {
    Write-Host "[Bonus] Installing Vision LLM SDKs (google-genai + openai) ..." -ForegroundColor Cyan
    Invoke-Checked $VenvPython @("-m", "pip", "install", "-r", (Join-Path $ToolDir "requirements-llm.txt"))
}

Write-Host "[3/4] Initializing project config & building PDF index ..." -ForegroundColor Cyan
$initArgs = @($CliScript, "init")
if ($Recursive) { $initArgs += "--recursive" }
if ($AiGuide) { $initArgs += @("--ai-guide", $AiGuide) }
Invoke-Checked $VenvPython $initArgs

Write-Host "[4/4] Setup complete!" -ForegroundColor Green
Write-Host "Try:" -ForegroundColor Cyan
Write-Host "  .\doc_kit\run.ps1 status"
Write-Host "  .\doc_kit\run.ps1 search `"your keyword`""
Write-Host "  .\doc_kit\run.ps1 toc"
Write-Host "  .\doc_kit\run.ps1 ocr .\photos --copy"
