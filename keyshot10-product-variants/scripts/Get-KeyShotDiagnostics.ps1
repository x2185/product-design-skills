[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Low')]
param(
    [Parameter(Mandatory)][string]$KeyShotExe,
    [string]$Report,
    [string[]]$Dump = @(),
    [string]$LogPath,
    [datetime]$Since = (Get-Date).AddHours(-4),
    [ValidateRange(1, 100)][int]$LogLines = 35,
    [int[]]$CloseReporterId = @()
)

$ErrorActionPreference = 'Stop'
$app = Get-Item -LiteralPath $KeyShotExe
if ($app.PSIsContainer -or $app.Name -ne 'keyshot.exe') { throw 'Select the KeyShot desktop executable.' }
. (Join-Path $PSScriptRoot 'KeyShotReporters.ps1')

function Read-RenderReport([string]$path) {
    $path = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($path)
    $summary = [ordered]@{ path = $path; status = 'unavailable' }
    $runtime = $null
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        try {
            $file = Get-Item -LiteralPath $path
            $result = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
            $kind = if ($result.material_registration_failed) { 'preview_material_registration' }
                    elseif ($result.image_failed) { 'render_image_failed' }
                    elseif ($result.status -eq 'error') { 'script_reported_error' }
            $summary = [ordered]@{
                path = $file.FullName; written_at = $file.LastWriteTime.ToString('o')
                status = $result.status; worker_status = $result.status; last_step = $result.active_step
                reported_failure = $kind; error = $result.error
                keyshot_version = $result.keyshot_version; cpu_render = $result.cpu_render
                renderer_initialization = $result.renderer_initialization
                completed_images = @($result.renders | Where-Object { $_ }).Count
                reused_images = $result.reused_images; retry = $result.retry
            }
            $runtime = $result.runtime
        }
        catch {
            $summary.status = 'unreadable'
            $summary.error = $_.Exception.Message
        }
    }
    $runtimePath = Join-Path ([IO.Path]::GetDirectoryName($path)) 'runtime.json'
    if (Test-Path -LiteralPath $runtimePath -PathType Leaf) {
        try {
            $runtime = Get-Content -LiteralPath $runtimePath -Raw -Encoding UTF8 | ConvertFrom-Json
        }
        catch { $summary.runtime_read_error = $_.Exception.Message }
    }
    if ($runtime.outcome) {
        $summary.status = $runtime.outcome
        $summary.runtime = $runtime
        if ($runtime.worker_status) { $summary.worker_status = $runtime.worker_status }
        if ($null -ne $runtime.verified_images) { $summary.completed_images = $runtime.verified_images }
    }
    $summary
}

function Read-KeyShotEvents([datetime]$start) {
    try {
        $events = @(Get-WinEvent -FilterHashtable @{
            LogName = 'Application'; StartTime = $start; Id = @(1000, 1001, 1002)
        } -ErrorAction Stop)
    }
    catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') {
            return @{ status = 'available'; records = @() }
        }
        return @{ status = 'unavailable'; error = $_.Exception.Message; records = @() }
    }
    $matched = @(
        foreach ($event in $events) {
            if ($event.ProviderName -notin @('Application Error', 'Application Hang', 'Windows Error Reporting')) {
                continue
            }
            [xml]$xml = $event.ToXml()
            $data = @{}
            foreach ($value in $xml.Event.EventData.Data) {
                $key = [string]$value.Name
                if ($key) { $data[$key] = [string]$value.'#text' }
            }
            if (($data.Values -join ' ') -notmatch '(?i)\bkeyshot(?:_headless)?\.exe\b' -and
                $event.Message -notmatch '(?i)\bkeyshot(?:_headless)?\.exe\b') { continue }
            [ordered]@{
                time = $event.TimeCreated.ToString('o'); id = $event.Id; provider = $event.ProviderName
                app = $data.AppName; module = $data.ModuleName; exception_code = $data.ExceptionCode
                details = $event.Message
            }
        }
    )
    @{ status = 'available'; records = @($matched | Select-Object -First 12) }
}

function Read-MinidumpSummary([string]$path) {
    try {
        $file = Get-Item -LiteralPath $path
        $reader = [IO.BinaryReader]::new([IO.File]::Open(
            $file.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite))
        try {
            $stream = $reader.BaseStream
            $length = $stream.Length
            if ($length -lt 32 -or $reader.ReadUInt32() -ne 0x504D444D) { throw 'Invalid Windows minidump header.' }
            $stream.Position = 8
            $streamCount = $reader.ReadUInt32()
            $directory = $reader.ReadUInt32()
            $stream.Position = 20
            $timestamp = $reader.ReadUInt32()
            if ($streamCount -gt 65536 -or $directory + 12L * $streamCount -gt $length) {
                throw 'Invalid minidump stream directory.'
            }
            $exception = $null
            $modules = $null
            $stream.Position = $directory
            for ($i = 0; $i -lt $streamCount; $i++) {
                $kind = $reader.ReadUInt32()
                $size = $reader.ReadUInt32()
                $offset = $reader.ReadUInt32()
                if ($kind -notin @(4, 6)) { continue }
                if ([long]$offset + $size -gt $length) { throw 'Incomplete minidump stream.' }
                if ($kind -eq 6) { $exception = @{ offset = $offset; size = $size } }
                else { $modules = @{ offset = $offset; size = $size } }
            }
            $result = [ordered]@{
                file = $file.Name; status = 'no_exception_stream'
                time = [DateTimeOffset]::FromUnixTimeSeconds($timestamp).ToLocalTime().ToString('o')
            }
            if (-not $exception) { return $result }
            if ($exception.size -lt 40) { throw 'Incomplete exception stream.' }
            $stream.Position = $exception.offset + 8L
            $result.exception_code = '0x{0:X8}' -f $reader.ReadUInt32()
            $stream.Position = $exception.offset + 24L
            $exceptionAddress = $reader.ReadUInt64()
            $parameterCount = $reader.ReadUInt32()
            if ($result.exception_code -eq '0xC0000005' -and $parameterCount -gt 0 -and $exception.size -ge 48) {
                $stream.Position = $exception.offset + 40L
                $result.access_operation = switch ($reader.ReadUInt64()) {
                    0 { 'read' }
                    1 { 'write' }
                    8 { 'execute' }
                    default { 'unknown' }
                }
            }
            if ($modules -and $modules.size -ge 4) {
                $stream.Position = $modules.offset
                $moduleCount = $reader.ReadUInt32()
                if (4L + 108L * $moduleCount -gt $modules.size) { throw 'Incomplete minidump module list.' }
                for ($i = 0; $i -lt $moduleCount; $i++) {
                    $stream.Position = $modules.offset + 4L + 108L * $i
                    $base = $reader.ReadUInt64()
                    $imageSize = $reader.ReadUInt32()
                    if ($exceptionAddress -lt $base -or $exceptionAddress - $base -ge $imageSize) { continue }
                    $stream.Position += 8
                    $nameOffset = $reader.ReadUInt32()
                    if ($nameOffset + 4L -gt $length) { break }
                    $stream.Position = $nameOffset
                    $nameSize = $reader.ReadUInt32()
                    if ($nameSize -gt 32768 -or $nameSize % 2 -ne 0 -or $stream.Position + $nameSize -gt $length) { break }
                    $name = [Text.Encoding]::Unicode.GetString($reader.ReadBytes($nameSize))
                    $result.fault_module = [IO.Path]::GetFileName($name.TrimEnd([char]0))
                    break
                }
            }
            $result.status = 'exception_metadata'
            $result
        }
        finally { $reader.Dispose() }
    }
    catch { [ordered]@{ file = [IO.Path]::GetFileName($path); status = 'unreadable'; error = $_.Exception.Message } }
}

$selected = $null
$first = $null
if ($Report) {
    if (Test-Path -LiteralPath $Report -PathType Container) { $Report = Join-Path $Report 'report.json' }
    $selected = Read-RenderReport $Report
    if ($selected.retry.first_stage) { $first = Read-RenderReport (Join-Path $selected.retry.first_stage 'report.json') }
}

$major = $app.VersionInfo.FileMajorPart
if (-not $LogPath) {
    $LogPath = @(foreach ($base in @($env:LOCALAPPDATA, $env:ProgramData)) {
        if ($base) {
            $candidate = Join-Path $base "Luxion/KeyShot $major/KeyShot.log"
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $candidate }
        }
    }) | Select-Object -First 1
}
$log = [ordered]@{ path = $LogPath; status = 'unavailable'; tail = @() }
if ($LogPath) {
    try {
        $log.tail = @(Get-Content -LiteralPath $LogPath -Encoding UTF8 -Tail $LogLines)
        $log.status = 'available'
    }
    catch { $log.error = $_.Exception.Message }
}
$events = Read-KeyShotEvents $Since
$dumps = @(foreach ($path in $Dump) { Read-MinidumpSummary $path })

$reporters = @(Get-KeyShotCrashReportProcess $app.DirectoryName)
$initial = @($reporters | Select-Object Id, StartTime)
$requested = @($CloseReporterId | Sort-Object -Unique)
$closed = @(
    foreach ($reporter in $reporters) {
        if ($reporter.Id -notin $requested -or $reporter.HasExited) { continue }
        if ($PSCmdlet.ShouldProcess("KeyShot crash reporter PID $($reporter.Id)", 'Close the report process')) {
            Stop-Process -InputObject $reporter
            if ($reporter.WaitForExit(5000)) { $reporter.Id }
        }
    }
)
$remaining = if ($requested.Count) {
    @(Get-KeyShotCrashReportProcess $app.DirectoryName | Select-Object Id, StartTime)
} else { $initial }

[pscustomobject]@{
    keyshot_exe = $app.FullName; version = $app.VersionInfo.FileVersion; event_since = $Since.ToString('o')
    selected_run = $selected; first_attempt = $first; application_events = $events
    keyshot_log = $log; dumps = $dumps
    reporters_before = $initial; closed_reporter_ids = $closed; remaining_reporters = @($remaining)
    unverified_requested_ids = @($requested | Where-Object { $_ -notin $initial.Id })
}
