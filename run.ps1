$ErrorActionPreference = "Stop"

# Always run from the project root directory
Set-Location $PSScriptRoot

$VenvDir = Join-Path $PSScriptRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvActivate = Join-Path $VenvDir "Scripts\Activate.ps1"
$RequirementsFile = Join-Path $PSScriptRoot "requirements.txt"
$AppFile = Join-Path $PSScriptRoot "app.py"

# Create virtual environment if it doesn't exist yet
if (-not ((Test-Path $VenvPython) -and (Test-Path $VenvActivate))) {
    Write-Host "Creating virtual environment in $VenvDir..."
    if (Get-Command python -ErrorAction SilentlyContinue) {
        & python -m venv $VenvDir
    }
    elseif (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv $VenvDir
    }
    else {
        Write-Error "Python 3 not found on PATH."
        exit 1
    }

    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

# Activate virtual environment
. $VenvActivate

# Check if dependencies are installed inside the venv; install if missing
$ErrorActionPreference = "Continue"
& $VenvPython -c "import streamlit, pandas" 2>$null
$DepsCheckExit = $LASTEXITCODE
$ErrorActionPreference = "Stop"

if ($DepsCheckExit -ne 0) {
    Write-Host "Installing dependencies from requirements.txt..."
    & $VenvPython -m pip install -r $RequirementsFile
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

# Launch Streamlit (opens browser automatically unless headless flags are passed)
& $VenvPython -m streamlit run $AppFile @args
exit $LASTEXITCODE
