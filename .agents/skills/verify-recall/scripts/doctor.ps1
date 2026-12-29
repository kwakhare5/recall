param(
    [string]$BackendUrl = "http://127.0.0.1:8000",
    [string]$FrontendUrl = "http://127.0.0.1:3000"
)

$ErrorActionPreference = "Continue"
$failures = 0

function Check-Url {
    param([string]$Label, [string]$Url)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5
        Write-Host "[OK] $Label -> HTTP $($resp.StatusCode)"
        return $resp
    } catch {
        Write-Host "[FAIL] $Label -> $($_.Exception.Message)"
        $script:failures += 1
        return $null
    }
}

$envPath = Join-Path (Split-Path (Split-Path (Split-Path (Split-Path $PSScriptRoot)))) "backend\.env"
if (Test-Path $envPath) {
    $lines = Get-Content $envPath
    foreach ($key in @("DATABASE_URL", "GEMINI_API_KEY")) {
        $present = $lines | Where-Object { $_ -match "^$key=.+" }
        if ($present) {
            Write-Host "[OK] backend/.env has $key"
        } else {
            Write-Host "[FAIL] backend/.env missing or empty $key"
            $failures += 1
        }
    }
    $hasChatKey = $lines | Where-Object { $_ -match "^(GEMINI_CHAT_API_KEY|GROQ_API_KEY)=.+" }
    if ($hasChatKey) {
        Write-Host "[OK] backend/.env has chat API key (GEMINI_CHAT_API_KEY or GROQ_API_KEY)"
    } else {
        Write-Host "[FAIL] backend/.env missing or empty GEMINI_CHAT_API_KEY / GROQ_API_KEY"
        $failures += 1
    }
} else {
    Write-Host "[FAIL] backend/.env not found at $envPath"
    $failures += 1
}

$health = Check-Url -Label "backend /health" -Url "$($BackendUrl.TrimEnd('/'))/health"
if ($null -ne $health) {
    try {
        $json = $health.Content | ConvertFrom-Json
        if ($json.status -eq "ok" -and $json.db -eq "ok") {
            Write-Host "[OK] backend health payload status=ok db=ok"
        } else {
            Write-Host "[FAIL] backend health payload unexpected: $($health.Content)"
            $failures += 1
        }
    } catch {
        Write-Host "[FAIL] backend health body is not JSON"
        $failures += 1
    }
}

$null = Check-Url -Label "frontend /" -Url "$($FrontendUrl.TrimEnd('/'))/"
$null = Check-Url -Label "frontend /app" -Url "$($FrontendUrl.TrimEnd('/'))/app"

if ($failures -gt 0) {
    Write-Host "DOCTOR_EXIT=1 ($failures failure(s))"
    exit 1
}

Write-Host "DOCTOR_EXIT=0"
exit 0
