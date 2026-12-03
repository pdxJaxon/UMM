[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repositoryRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repositoryRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project Python environment not found: $python"
}

Push-Location (Join-Path $repositoryRoot "backend")
try {
    & $python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=80
    if ($LASTEXITCODE -ne 0) {
        throw "Backend regression tests failed."
    }
}
finally {
    Pop-Location
}

Push-Location (Join-Path $repositoryRoot "frontend\angular-app")
try {
    npm run test:unit
    if ($LASTEXITCODE -ne 0) {
        throw "Frontend unit tests failed."
    }
    npm run build
    if ($LASTEXITCODE -ne 0) {
        throw "Frontend build failed."
    }
}
finally {
    Pop-Location
}