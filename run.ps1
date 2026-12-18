<#
.SYNOPSIS
    Unified CLI entrypoint for doc_kit.
.EXAMPLE
    .\doc_kit\run.ps1 status
    .\doc_kit\run.ps1 index --force
    .\doc_kit\run.ps1 search "RAID rebuild time"
    .\doc_kit\run.ps1 search "RAID 2.0+" --exact
    .\doc_kit\run.ps1 read training --pages 158
    .\doc_kit\run.ps1 render training --pages 158 --dpi 180
    .\doc_kit\run.ps1 toc "replication"
    Get-Clipboard | .\doc_kit\run.ps1 quiz
    .\doc_kit\run.ps1 ocr .\photos -o .\extracted
    .\doc_kit\run.ps1 export-qa
    .\doc_kit\run.ps1 deploy "C:\path\to\NewProject"
#>
$ErrorActionPreference = "Stop"
$ToolDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ToolDir ".venv\Scripts\python.exe"
$CliScript = Join-Path $ToolDir "doc_kit.py"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Virtual environment not found. Running setup.ps1 first..." -ForegroundColor Yellow
    & (Join-Path $ToolDir "setup.ps1")
}

$pipedLines = @($input)
if ($pipedLines.Count -gt 0) {
    $pipedText = $pipedLines -join "`n"
    $pipedText | & $VenvPython $CliScript @args
} else {
    & $VenvPython $CliScript @args
}
exit $LASTEXITCODE
