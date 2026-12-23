$ErrorActionPreference = "Stop"

# The checks that need no Slicer, in the order that fails soonest. The pre-push
# hook (scripts/git-hooks/pre-push) and CI (.github/workflows/fast-checks.yml)
# both run this script, so a new step is added here and nowhere else.

$repositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$pythonPath = Join-Path $repositoryRoot ".venv\Scripts\python.exe"
$qualityScriptPath = Join-Path $PSScriptRoot "run-python-quality.ps1"
$simulatorTestsPath = Join-Path $repositoryRoot "tools\simulators\tests\run_tests.py"
$processingTestsPath = Join-Path $repositoryRoot "tools\processing\tests\run_tests.py"

if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    Write-Host "ERROR: The repository virtual environment is missing: $pythonPath" -ForegroundColor Red
    Write-Host "Create it from the repository root:"
    Write-Host "  py -3.10 -m venv .venv"
    Write-Host "  .\.venv\Scripts\python.exe -m pip install -r tools\processing\requirements.txt -r tools\simulators\requirements-dev.txt"
    exit 1
}

$steps = @(
    @{ Name = "Python quality"; Run = { & $qualityScriptPath } },
    @{ Name = "Simulator tests"; Run = { & $pythonPath $simulatorTestsPath } },
    @{ Name = "Processing tests"; Run = { & $pythonPath $processingTestsPath } }
)

$summary = @()
$failedStep = $null

Push-Location -LiteralPath $repositoryRoot
try {
    foreach ($step in $steps) {
        Write-Host ""
        Write-Host "==== $($step.Name) ===="
        $timer = [System.Diagnostics.Stopwatch]::StartNew()
        $global:LASTEXITCODE = 0
        & $step.Run
        $stepExitCode = $LASTEXITCODE
        $seconds = [math]::Round($timer.Elapsed.TotalSeconds, 1)

        if ($stepExitCode -ne 0) {
            $summary += "FAILED  $($step.Name) ($seconds s, exit code $stepExitCode)"
            $failedStep = $step.Name
            break
        }
        $summary += "passed  $($step.Name) ($seconds s)"
    }
}
finally {
    Pop-Location
}

Write-Host ""
Write-Host "==== Fast checks ===="
$summary | ForEach-Object { Write-Host $_ }

if ($null -ne $failedStep) {
    Write-Host "ERROR: Fast checks stopped at '$failedStep'." -ForegroundColor Red
    exit 1
}

Write-Host "Fast checks passed."
exit 0
