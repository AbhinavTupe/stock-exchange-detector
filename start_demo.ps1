param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8007,
    [ValidateRange(30, 300)]
    [int]$DetectorTimeoutSeconds = 120
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$Baseline = Join-Path $ProjectRoot 'data\phase11_15_history.sqlite3'
if (-not (Test-Path $Python -PathType Leaf)) {
    throw "Project virtual-environment Python was not found: $Python"
}
if (-not (Test-Path $Baseline -PathType Leaf)) {
    throw "Required Phase 11.15 reference database was not found: $Baseline"
}

$Listener = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
if ($Listener) {
    $Processes = $Listener | ForEach-Object {
        Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)" -ErrorAction SilentlyContinue
    } | ForEach-Object { "$($_.ProcessId): $($_.CommandLine)" }
    throw "Port $Port is already in use. No services were started. $($Processes -join '; ')"
}

$RunId = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
$DatabaseName = "presentation_live_$RunId.sqlite3"
$DatabaseRelative = "data\$DatabaseName"
$DatabasePath = Join-Path $ProjectRoot $DatabaseRelative
if (Test-Path $DatabasePath) {
    throw "Refusing to overwrite an existing demo database: $DatabasePath"
}

$LogDirectory = Join-Path $ProjectRoot 'data\demo-logs'
New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
$WorkerOut = Join-Path $LogDirectory "worker_$RunId.out.log"
$WorkerErr = Join-Path $LogDirectory "worker_$RunId.err.log"
$ApiOut = Join-Path $LogDirectory "api_$RunId.out.log"
$ApiErr = Join-Path $LogDirectory "api_$RunId.err.log"

$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = $DatabaseRelative
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = $Baseline

$Worker = $null
$Api = $null
try {
    $Worker = Start-Process -FilePath $Python `
        -ArgumentList @(
            '-m', 'telemetry.worker',
            '--database', $DatabaseRelative,
            '--simulation-start-utc', '2026-11-06T04:48:00+00:00'
        ) `
        -WorkingDirectory $ProjectRoot `
        -RedirectStandardOutput $WorkerOut `
        -RedirectStandardError $WorkerErr `
        -PassThru

    Start-Sleep -Seconds 2
    if ($Worker.HasExited) {
        throw "Telemetry worker exited during startup. Inspect $WorkerErr"
    }

    $Api = Start-Process -FilePath $Python `
        -ArgumentList @(
            '-m', 'uvicorn', 'telemetry.api:app',
            '--host', '127.0.0.1',
            '--port', "$Port"
        ) `
        -WorkingDirectory $ProjectRoot `
        -RedirectStandardOutput $ApiOut `
        -RedirectStandardError $ApiErr `
        -PassThru

    $BaseUrl = "http://127.0.0.1:$Port"
    $Health = $null
    $HealthDeadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $HealthDeadline) {
        if ($Api.HasExited) {
            throw "FastAPI exited during startup. Inspect $ApiErr"
        }
        if ($Worker.HasExited) {
            throw "Telemetry worker exited during API startup. Inspect $WorkerErr"
        }
        try {
            $Health = Invoke-RestMethod -Uri "$BaseUrl/api/health" -TimeoutSec 3
            break
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if ($null -eq $Health -or $Health.status -ne 'ok' -or
        -not $Health.database_available -or $Health.simulation_speed -ne 60) {
        throw 'API health did not confirm the expected accelerated NSE_SIM database.'
    }

    $CalendarCheck = @'
import json, sqlite3, sys
db, = sys.argv[1:]
connection = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True)
row = connection.execute(
    "SELECT is_trading_day FROM market_calendar_dates WHERE local_date = ?",
    ("2026-11-06",),
).fetchone()
connection.close()
print(json.dumps({"date": "2026-11-06", "is_trading_day": bool(row and row[0])}))
'@
    $CalendarJson = $CalendarCheck | & $Python - $DatabasePath
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not verify the generated database market calendar.'
    }
    $Calendar = $CalendarJson | ConvertFrom-Json
    if (-not $Calendar.is_trading_day) {
        throw 'The selected simulated date is not a trading day in the initialized database.'
    }

    $Deadline = (Get-Date).AddSeconds($DetectorTimeoutSeconds)
    $NormalVerified = $false
    $PreviousTimestamp = $null
    $FreshTelemetryVerified = $false
    while ((Get-Date) -lt $Deadline) {
        if ($Api.HasExited -or $Worker.HasExited) {
            throw "A demo service exited. Inspect $WorkerErr and $ApiErr"
        }

        try {
            $Telemetry = Invoke-RestMethod -Uri "$BaseUrl/api/telemetry?limit=1" -TimeoutSec 5
            $Latest = $Telemetry.items[0]
            if ($null -ne $Latest -and $Latest.timestamp_utc -ne $PreviousTimestamp) {
                if ($null -ne $PreviousTimestamp) {
                    $FreshTelemetryVerified = $true
                }
                $PreviousTimestamp = $Latest.timestamp_utc
            }

            $Live = Invoke-RestMethod -Uri "$BaseUrl/api/experimental/live" -TimeoutSec 5
            $Phase18 = @($Live.phase11_18.items | Where-Object {
                $_.readiness_state -eq 'BASELINE_READY' -and $_.status -eq 'NORMAL'
            })

            $Comparison = Invoke-RestMethod -Uri "$BaseUrl/api/experimental/15m?limit=10" -TimeoutSec 5
            $NormalBucket = $null
            foreach ($Bucket in @($Comparison.items)) {
                $MetricNames = @($Bucket.metrics.PSObject.Properties.Name)
                if ($MetricNames.Count -ne 3) { continue }
                $ValidNormalMetrics = @($Bucket.metrics.PSObject.Properties | Where-Object {
                    $_.Value.readiness_state -eq 'BASELINE_READY' -and
                    $_.Value.experimental_status -eq 'NORMAL' -and
                    $_.Value.isolation_forest_status -eq 'NORMAL'
                })
                if ($ValidNormalMetrics.Count -eq 3) {
                    $NormalBucket = $Bucket
                    break
                }
            }

            if ($FreshTelemetryVerified -and $Phase18.Count -eq 3 -and $null -ne $NormalBucket) {
                $NormalVerified = $true
                break
            }
        } catch {
            Start-Sleep -Seconds 1
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $NormalVerified) {
        throw "Timed out waiting for fresh telemetry and baseline-ready NORMAL decisions from all detectors. Logs: $WorkerErr; $ApiErr"
    }

    $DashboardUrl = "$BaseUrl/dashboard/"
    Start-Process $DashboardUrl

    Write-Host ''
    Write-Host 'NSE_SIM presentation demo is ready.'
    Write-Host "Dashboard:             $DashboardUrl"
    Write-Host "API health:            $BaseUrl/api/health"
    Write-Host "Database (new):        $DatabasePath"
    Write-Host 'Simulated start:       2026-11-06 10:18 IST (Asia/Kolkata)'
    Write-Host "Market calendar:       $($Calendar.date) is a trading day"
    Write-Host "Latest sample (UTC):   $($Latest.timestamp_utc)"
    Write-Host "Phase 11.18 status:    $($Phase18.status -join ', ')"
    Write-Host "Bucket session:        $($NormalBucket.session_phase)"
    Write-Host "Phase 11.10 statuses:  $(($NormalBucket.metrics.PSObject.Properties | ForEach-Object { $_.Value.experimental_status }) -join ', ')"
    Write-Host "Isolation Forest:      $(($NormalBucket.metrics.PSObject.Properties | ForEach-Object { $_.Value.isolation_forest_status }) -join ', ')"
    Write-Host "Worker PID:            $($Worker.Id)"
    Write-Host "API PID:               $($Api.Id)"
    Write-Host "Worker logs:           $WorkerOut ; $WorkerErr"
    Write-Host "API logs:              $ApiOut ; $ApiErr"
    Write-Host ''
    Write-Host 'Use the dashboard injection controls for the CPU HIGH demonstration.'
    Write-Host 'At 60x the clock reaches market close about 5.2 minutes after 10:18 IST.'
} catch {
    foreach ($Process in @($Api, $Worker)) {
        if ($null -ne $Process -and -not $Process.HasExited) {
            Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
        }
    }
    throw
}
