[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$RhinoExe,
    [Parameter(Mandatory)][string]$Job,
    [Parameter(Mandatory)][string]$Report,
    [ValidateRange(30, 600)][int]$TimeoutSeconds = 120
)

$ErrorActionPreference = 'Stop'
$app = Get-Item -LiteralPath $RhinoExe
$jobFile = Get-Item -LiteralPath $Job
if ($app.PSIsContainer -or $app.Name -ne 'Rhino.exe') { throw 'Choose the Rhino executable.' }
if (Test-Path -LiteralPath $Report) { throw 'Choose a new report file.' }
$configuration = Get-Content -LiteralPath $jobFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($expected in $configuration.expected_sha256.PSObject.Properties) {
    if ($expected.Name -notin @('before', 'after') -or $expected.Value -notmatch '^[0-9a-f]{64}$') {
        throw 'Expected SHA-256 requires a before or after model and a 64-digit digest.'
    }
    $model = $configuration.($expected.Name)
    if (-not $model -or -not [IO.Path]::IsPathRooted($model)) { throw "Missing absolute $($expected.Name) model path." }
    if ((Get-FileHash -LiteralPath $model -Algorithm SHA256).Hash -ne $expected.Value) {
        throw "The $($expected.Name) model differs from the confirmed version. Refresh the measurement targets."
    }
}

$stage = Join-Path ([IO.Path]::GetTempPath()) ('rhino-review-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null
$script = Join-Path $stage 'rhino_geometry_review.py'
$result = Join-Path $stage 'report.json'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'rhino_geometry_review.py') -Destination $script
Copy-Item -LiteralPath $jobFile.FullName -Destination (Join-Path $stage 'job.json')

$macro = '/nosplash /notemplate /runscript="-_RunPythonScript ""' + $script + '"" _-Exit"'
$process = Start-Process -FilePath $app.FullName -ArgumentList $macro -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $stage 'stdout.log') -RedirectStandardError (Join-Path $stage 'stderr.log')
try {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-Path -LiteralPath $result)) {
        if ($process.HasExited -and -not (Test-Path -LiteralPath $result)) {
            throw "Rhino exited without a report. See $stage"
        }
        if ($timer.Elapsed.TotalSeconds -ge $TimeoutSeconds) {
            $progress = Join-Path $stage 'progress.log'
            $lastStep = if (Test-Path -LiteralPath $progress) { Get-Content -LiteralPath $progress -Tail 1 } else { 'starting Rhino' }
            throw "Rhino did not complete the review. Last step $lastStep. See $stage"
        }
        Start-Sleep -Milliseconds 500
    }
    $data = Get-Content -LiteralPath $result -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($data.status -ne 'complete') { throw ("Rhino review failed. See " + $result + "`n" + $data.traceback) }
    [IO.File]::Copy($result, $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Report), $false)
}
finally {
    try {
        if (-not $process.HasExited -and -not $process.WaitForExit(2500)) {
            Stop-Process -InputObject $process -ErrorAction SilentlyContinue
            if (-not $process.WaitForExit(5000)) { throw "The Rhino review process may still be running. See $stage" }
        }
    }
    finally { $process.Dispose() }
}
