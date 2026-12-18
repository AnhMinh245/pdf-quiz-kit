<#
.SYNOPSIS
    Interactive real-time fuzzy search over doc_kit Markdown PDF cache using ripgrep (rg) + fzf.
.EXAMPLE
    .\doc_kit\fuzzy.ps1
    .\doc_kit\fuzzy.ps1 "keyword"
#>
param(
    [string]$InitialQuery = ""
)

$ToolDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$CacheDir = Join-Path $ToolDir "cache"

$mdFiles = @()
if (Test-Path $CacheDir) {
    $mdFiles = @(Get-ChildItem -Path $CacheDir -Filter "*.md" -File | Where-Object { $_.Name -ne "TOC.md" })
}
if ($mdFiles.Count -eq 0) {
    Write-Host "Markdown cache not found. Building index first..." -ForegroundColor Yellow
    & (Join-Path $ToolDir "run.ps1") index
}

if (-not (Get-Command rg -ErrorAction SilentlyContinue)) {
    Write-Error "ripgrep (rg) is required. Install via: winget install BurntSushi.ripgrep.MSVC"
    exit 1
}
if (-not (Get-Command fzf -ErrorAction SilentlyContinue)) {
    Write-Error "fzf is required. Install via: winget install junegunn.fzf"
    exit 1
}

Push-Location $CacheDir
try {
    $rgPrefix = "rg --column --line-number --no-heading --color=always --smart-case"
    $selected = fzf --ansi --disabled --query "$InitialQuery" `
        --bind "start:reload:$rgPrefix {q} *.md || rem" `
        --bind "change:reload:$rgPrefix {q} *.md || rem" `
        --delimiter : `
        --preview "powershell -NoProfile -Command `"`$l=[int]{2}; `$s=[math]::Max(1,`$l-8); `$e=`$l+15; Get-Content '{1}' | Select-Object -Index (`$s..`$e)`"" `
        --preview-window "down,60%,wrap"
    if ($selected) {
        Write-Host "`nSelected: $selected" -ForegroundColor Green
    }
} finally {
    Pop-Location
}
