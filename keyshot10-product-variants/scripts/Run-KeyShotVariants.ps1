[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$KeyShotExe,
    [Parameter(Mandatory)][string]$Scene,
    [Parameter(Mandatory)][string]$Job,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [ValidateRange(30, 3600)][int]$TimeoutSeconds = 600,
    [switch]$RetryOnRenderInterruption,
    [switch]$InitializeBeforeRender,
    [string]$ResumeFrom
)

$ErrorActionPreference = 'Stop'
$app = Get-Item -LiteralPath $KeyShotExe
$source = Get-Item -LiteralPath $Scene
$jobFile = Get-Item -LiteralPath $Job
if ($app.PSIsContainer -or $app.Name -ne 'keyshot.exe') { throw 'Select the KeyShot desktop executable.' }
if ($source.PSIsContainer -or $source.Extension -ne '.bip') { throw 'Select a KeyShot BIP scene.' }
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Choose a new output directory.' }
. (Join-Path $PSScriptRoot 'KeyShotReporters.ps1')

function Assert-NoKeyShotCrashReport([string]$checkpointReport) {
    $reporters = @(Get-KeyShotCrashReportProcess $app.DirectoryName)
    if ($reporters.Count) {
        $message = 'A KeyShot Report Problem window is open. Close it before starting another render.'
        if ($checkpointReport) { $message += " Continue the verified images with -ResumeFrom $checkpointReport" }
        throw $message
    }
}

function Add-KeyShotReportObservations([hashtable]$observed, [string]$when, $step) {
    foreach ($reporter in @(Get-KeyShotCrashReportProcess $app.DirectoryName)) {
        if (-not $observed.ContainsKey($reporter.Id)) {
            $observed[$reporter.Id] = [ordered]@{
                process_id = $reporter.Id; observed_at = (Get-Date).ToString('o')
                when = $when; active_step = $step
            }
        }
    }
}

Assert-NoKeyShotCrashReport $ResumeFrom
$configuration = Get-Content -LiteralPath $jobFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json

function Get-RenderAssets {
    foreach ($asset in $configuration.assets) {
        if (-not $asset.path) { throw 'An external render asset needs a path.' }
        $assetPath = $asset.path
        if (-not [IO.Path]::IsPathRooted($assetPath)) {
            $assetPath = Join-Path $jobFile.DirectoryName $assetPath
        }
        if (-not (Test-Path -LiteralPath $assetPath -PathType Leaf)) {
            throw "Missing render asset: $assetPath"
        }
        $assetHash = (Get-FileHash -LiteralPath $assetPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($asset.sha256 -and $assetHash -ne $asset.sha256) {
            throw "Render asset differs from the project profile: $assetPath"
        }
        [ordered]@{ path = (Get-Item -LiteralPath $assetPath).FullName; sha256 = $assetHash }
    }
}

$assets = @(Get-RenderAssets)
$assetsJson = ConvertTo-Json -InputObject $assets -Depth 8 -Compress
$expectedFiles = @(
    if ($configuration.mode -ne 'inspect') {
        foreach ($variant in $configuration.variants) {
            foreach ($view in $configuration.views) {
                if ($null -eq $variant.views -or $view.slug -cin $variant.views) {
                    "$($variant.slug)--$($view.slug).png"
                }
            }
        }
    }
)
$fileCollision = $expectedFiles | Group-Object -CaseSensitive -NoElement |
    Where-Object Count -GT 1 | Select-Object -First 1
if ($fileCollision) { throw "Two variant and view pairs would write $($fileCollision.Name). Change one of their slugs." }

$sceneHashExpected = $configuration.scene_sha256
if ($sceneHashExpected -and (Get-FileHash -LiteralPath $source.FullName -Algorithm SHA256).Hash -ne $sceneHashExpected) {
    throw "Scene differs from the project profile: $($source.FullName)"
}

$stage = Join-Path $env:TEMP ('keyshot-variants-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
[System.IO.Directory]::CreateDirectory($stage) | Out-Null
$runner = Join-Path $stage 'render_variants.py'
$stagedScene = Join-Path $stage 'scene.bip'
try {
    Copy-Item -LiteralPath $source.FullName -Destination $stagedScene
    $sceneHash = (Get-FileHash -LiteralPath $stagedScene -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($sceneHashExpected -and $sceneHashExpected -ne $sceneHash) {
        throw "Scene differs from the project profile: $($source.FullName)"
    }
}
catch {
    if (Test-Path -LiteralPath $stagedScene -PathType Leaf) {
        try { Remove-Item -LiteralPath $stagedScene }
        catch { Write-Warning "Could not remove the staged BIP. $($_.Exception.Message)" }
    }
    throw
}
Copy-Item -LiteralPath $jobFile.FullName -Destination (Join-Path $stage 'job.json')
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'render_variants.py') -Destination $runner
$inputs = [ordered]@{
    scene = $sceneHash
    job = (Get-FileHash -LiteralPath (Join-Path $stage 'job.json')).Hash.ToLowerInvariant()
    worker = (Get-FileHash -LiteralPath $runner).Hash.ToLowerInvariant()
    assets = $assets
}
$inputs | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $stage 'inputs.json') -Encoding UTF8

if ($InitializeBeforeRender -and $configuration.mode -ne 'inspect') {
    [IO.File]::WriteAllText((Join-Path $stage 'initialize-renderer'), '')
}

function Test-RenderPixels([string]$path) {
    Add-Type -AssemblyName System.Drawing
    if (-not ('KeyShotReviewPixels' -as [type])) {
        Add-Type -TypeDefinition @'
public static class KeyShotReviewPixels
{
    public static bool HasContent(byte[] pixels, bool transparent)
    {
        int first = 0;
        bool hasFirst = false, differs = false, hasBackground = false, hasVisible = false;
        for (int i = 0; i < pixels.Length; i += 4)
        {
            int alpha = pixels[i + 3];
            int pixel = alpha == 0 ? 0 : pixels[i] | (pixels[i + 1] << 8)
                                      | (pixels[i + 2] << 16) | (alpha << 24);
            if (!hasFirst) { first = pixel; hasFirst = true; }
            differs |= first != pixel;
            hasBackground |= alpha == 0;
            hasVisible |= alpha > 0;
            if (differs && hasVisible && (!transparent || hasBackground)) return true;
        }
        return false;
    }
}
'@
    }
    $stream = [IO.File]::OpenRead($path)
    try {
        $image = [Drawing.Image]::FromStream($stream, $false, $true)
        try {
            if ($image.RawFormat.Guid -ne [Drawing.Imaging.ImageFormat]::Png.Guid -or
                $image.Width -ne $configuration.width -or $image.Height -ne $configuration.height) {
                return $false
            }
            $rect = [Drawing.Rectangle]::new(0, 0, $image.Width, $image.Height)
            $bits = $image.LockBits($rect, [Drawing.Imaging.ImageLockMode]::ReadOnly,
                                    [Drawing.Imaging.PixelFormat]::Format32bppArgb)
            try {
                $rowBytes = 4 * $image.Width
                $pixels = [byte[]]::new($rowBytes * $image.Height)
                if ($bits.Stride -eq $rowBytes) {
                    [Runtime.InteropServices.Marshal]::Copy($bits.Scan0, $pixels, 0, $pixels.Length)
                } else {
                    for ($y = 0; $y -lt $image.Height; $y++) {
                        $row = [IntPtr]::Add($bits.Scan0, $y * $bits.Stride)
                        [Runtime.InteropServices.Marshal]::Copy($row, $pixels, $y * $rowBytes, $rowBytes)
                    }
                }
                return [KeyShotReviewPixels]::HasContent($pixels, [bool]$configuration.transparent)
            }
            finally { $image.UnlockBits($bits) }
        }
        finally { $image.Dispose() }
    }
    finally { $stream.Dispose() }
}

function Get-HealthyRenders($previousReport, [string]$directory) {
    $seen = @{}
    foreach ($entry in $previousReport.renders) {
        $filename = $entry.file
        if ($filename -cnotmatch '^[a-z0-9-]+--[a-z0-9-]+\.png$' -or
            $filename -cnotin $expectedFiles -or $seen.ContainsKey($filename) -or
            $entry.sha256 -cnotmatch '^[0-9a-f]{64}$') { continue }
        $path = Join-Path $directory $filename
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $entry.sha256) { continue }
        try {
            if (Test-RenderPixels $path) {
                $seen[$filename] = $true
                $entry
            }
        }
        catch {
            Write-Verbose "Could not decode $path. $($_.Exception.Message)"
        }
    }
}

function Copy-RenderCheckpoint($previousReport, [string]$from, [string]$into, [array]$healthy) {
    if ($previousReport.render_signature -cnotmatch '^[0-9a-f]{64}$' -or -not $healthy.Count) { return }
    $checkpoint = Join-Path $into 'checkpoint'
    [IO.Directory]::CreateDirectory($checkpoint) | Out-Null
    foreach ($image in $healthy) {
        Copy-Item -LiteralPath (Join-Path $from $image.file) -Destination $checkpoint
    }
    [ordered]@{ render_signature = $previousReport.render_signature; renders = $healthy } |
        ConvertTo-Json -Depth 24 | Set-Content -LiteralPath (Join-Path $checkpoint 'report.json') -Encoding UTF8
}

function Copy-OriginalRenderCandidates($reference, [string]$directory) {
    if (-not $reference) { return }
    try {
        $file = Get-Item -LiteralPath $reference.path
        $original = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($original.status -ne 'complete') { return }
        $checked = @(Get-HealthyRenders $original $file.DirectoryName |
            Where-Object { $_.variant -ceq 'original' -and $_.view -cin $reference.views })
        if (-not $checked.Count) { return }
        $candidates = Join-Path $directory 'original-candidates'
        [IO.Directory]::CreateDirectory($candidates) | Out-Null
        foreach ($image in $checked) {
            Copy-Item -LiteralPath (Join-Path $file.DirectoryName $image.file) -Destination $candidates
        }
        $original.renders = $checked
        $original | ConvertTo-Json -Depth 32 |
            Set-Content -LiteralPath (Join-Path $candidates 'report.json') -Encoding UTF8
    }
    catch { Write-Verbose "Original images could not be prepared for reuse. $($_.Exception.Message)" }
}

if ($ResumeFrom) {
    $previousFile = Get-Item -LiteralPath $ResumeFrom
    if ($previousFile.PSIsContainer -or $previousFile.Name -ne 'report.json') {
        throw 'ResumeFrom needs the report.json of an earlier attempt.'
    }
    $previousReport = Get-Content -LiteralPath $previousFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
    $healthy = @(Get-HealthyRenders $previousReport $previousFile.DirectoryName)
    Copy-RenderCheckpoint $previousReport $previousFile.DirectoryName $stage $healthy
}

function Write-KeyShotRuntime([string]$directory, $runtime) {
    $runtime | ConvertTo-Json -Depth 12 |
        Set-Content -LiteralPath (Join-Path $directory 'runtime.json') -Encoding UTF8
}

function Invoke-KeyShotAttempt([string]$directory, [string]$checkpointReport) {
    Assert-NoKeyShotCrashReport $checkpointReport
    $attemptScript = Join-Path $directory 'render_variants.py'
    $attemptReport = Join-Path $directory 'report.json'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $process = Start-Process -FilePath $app.FullName -ArgumentList @('-script', ('"' + $attemptScript + '"')) `
        -RedirectStandardOutput (Join-Path $directory 'stdout.log') `
        -RedirectStandardError (Join-Path $directory 'stderr.log') -WindowStyle Hidden -PassThru
    $jobReport = $null
    $seenReporters = @{}
    try {
        while ($true) {
            Add-KeyShotReportObservations $seenReporters 'during_attempt' $jobReport.active_step
            if (Test-Path -LiteralPath $attemptReport) {
                $jobReport = Get-Content -LiteralPath $attemptReport -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($jobReport.status -in @('complete', 'error')) { break }
            }
            if ($process.HasExited -or $timer.Elapsed.TotalSeconds -ge $TimeoutSeconds) { break }
            Start-Sleep -Milliseconds 500
        }
        $outcome = $jobReport.status
        if ($outcome -notin @('complete', 'error')) {
            if ($process.HasExited) { $outcome = 'exited' } else { $outcome = 'timed_out' }
        }
        $step = $jobReport.active_step
        $result = [pscustomobject]@{
            Outcome = $outcome
            Report = $jobReport
            Stage = $directory
            Seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 2)
            Healthy = @()
            Runtime = $null
            InRender = $jobReport.status -eq 'rendering' -and @($jobReport.renders).Count -lt $expectedFiles.Count -and
                ($step.action -eq 'prepare_material' -or
                 ($step.action -eq 'render_png' -and $step.file -notin @($jobReport.renders.file)))
        }
    }
    finally {
        try {
            if (-not $process.HasExited) {
                Stop-Process -InputObject $process -ErrorAction SilentlyContinue
                if (-not $process.WaitForExit(5000)) { throw "KeyShot process did not stop. See $directory" }
            }
        }
        finally { $process.Dispose() }
    }
    Add-KeyShotReportObservations $seenReporters 'after_process_exit' $jobReport.active_step
    $result.Runtime = [ordered]@{
        outcome = $result.Outcome; worker_status = $jobReport.status; wall_seconds = $result.Seconds
        observed_reporters = @($seenReporters.Values | Sort-Object { $_.observed_at })
        expected_images = $expectedFiles.Count; verified_images = 0; missing_images = $expectedFiles
    }
    try {
        Confirm-RenderInputs $directory
        $result.Healthy = @(Get-HealthyRenders $jobReport $directory)
        $result.Runtime.verified_images = $result.Healthy.Count
        $result.Runtime.missing_images = @($expectedFiles | Where-Object { $_ -cnotin $result.Healthy.file })
        if ($result.Outcome -eq 'complete' -and $result.Runtime.missing_images.Count) {
            $result.Outcome = 'invalid_images'
        }
    }
    catch {
        $result.Outcome = 'validation_error'
        $result.Runtime.validation_error = $_.Exception.Message
        throw
    }
    finally {
        $result.Runtime.outcome = $result.Outcome
        Write-KeyShotRuntime $directory $result.Runtime
    }
    $result
}

function Confirm-RenderInputs([string]$directory) {
    foreach ($inputFile in @(@{name='scene.bip'; hash=$sceneHash}, @{name='job.json'; hash=$inputs.job},
                              @{name='render_variants.py'; hash=$inputs.worker})) {
        $actual = (Get-FileHash -LiteralPath (Join-Path $directory $inputFile.name)).Hash
        if ($actual -ne $inputFile.hash) { throw "Staged $($inputFile.name) changed. See $directory" }
    }
    if ($assetsJson -cne (ConvertTo-Json -InputObject @(Get-RenderAssets) -Depth 8 -Compress)) {
        throw "External render assets changed. See $directory"
    }
}

# Keep the first process and its possible retry in the same desktop session slot.
$renderMutex = [Threading.Mutex]::new($false, 'Local\Codex.KeyShot10.Rendering')
$ownsMutex = $false
try {
    try { $ownsMutex = $renderMutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { throw 'A KeyShot automation batch is already running in this desktop session.' }

    Copy-OriginalRenderCandidates $configuration.original_report $stage
    $attempt = Invoke-KeyShotAttempt $stage $ResumeFrom
    $firstAttempt = $null
    $renderInterrupted = $attempt.InRender -and $attempt.Outcome -in @('timed_out', 'exited')
    $interruptedAfterInitialization = $renderInterrupted -and $attempt.Report.renderer_initialization
    if ($RetryOnRenderInterruption -and -not $interruptedAfterInitialization -and
        ($renderInterrupted -or $attempt.Outcome -eq 'invalid_images' -or
         ($attempt.Outcome -eq 'error' -and ($attempt.Report.image_failed -or $attempt.Report.material_registration_failed)))) {
        $firstAttempt = $attempt
        $recoveryStage = $stage + '-retry'
        [IO.Directory]::CreateDirectory($recoveryStage) | Out-Null
        Copy-Item -LiteralPath @($runner, $stagedScene, (Join-Path $stage 'job.json'),
                               (Join-Path $stage 'inputs.json')) -Destination $recoveryStage
        Copy-RenderCheckpoint $attempt.Report $stage $recoveryStage $attempt.Healthy
        Copy-OriginalRenderCandidates $configuration.original_report $recoveryStage
        [IO.File]::WriteAllText((Join-Path $recoveryStage 'initialize-renderer'), '')
        $attempt = Invoke-KeyShotAttempt $recoveryStage (Join-Path $firstAttempt.Stage 'report.json')
    }
}
finally {
    if ($ownsMutex) { $renderMutex.ReleaseMutex() }
    $renderMutex.Dispose()
}

$jobReport = $attempt.Report
$healthy = $attempt.Healthy
if ($attempt.Outcome -ne 'complete') {
    $details = "See $($attempt.Stage)"
    if ($firstAttempt) { $details += ". First attempt: $($firstAttempt.Stage)" }
    if ($interruptedAfterInitialization) {
        $details += ". The initialized attempt was interrupted. Diagnose this attempt before retrying. Checkpoint: $(Join-Path $attempt.Stage 'report.json')"
    }
    if ($attempt.Outcome -eq 'error') { throw "KeyShot reported an error. $details`n$($jobReport.error)" }
    if ($attempt.Outcome -eq 'invalid_images') {
        $missing = $attempt.Runtime.missing_images -join ', '
        throw "Image verification failed for $missing. $details"
    }
    $progress = $jobReport.active_step | ConvertTo-Json -Compress
    if ($attempt.Outcome -eq 'exited') { throw "KeyShot exited before producing a final report. Last step: $progress. $details" }
    throw "KeyShot did not finish within the configured limit. Last step: $progress. $details"
}

$stage = $attempt.Stage
$reportFile = Join-Path $stage 'report.json'
$jobReport.renders = $healthy
$jobReport | Add-Member -NotePropertyName source_scene_sha256 -NotePropertyValue $sceneHash -Force
$jobReport | Add-Member -NotePropertyName input_assets -NotePropertyValue $assets -Force
$reusedCount = @($healthy | Where-Object reused -eq $true).Count
$jobReport | Add-Member -NotePropertyName reused_images -NotePropertyValue $reusedCount -Force
$originalReuseCount = @($healthy | Where-Object reused_original -eq $true).Count
$jobReport | Add-Member -NotePropertyName original_images_reused -NotePropertyValue $originalReuseCount -Force
$jobReport | Add-Member -NotePropertyName runtime -NotePropertyValue $attempt.Runtime -Force
if ($firstAttempt) {
    $jobReport | Add-Member -NotePropertyName retry -NotePropertyValue @{
        first_outcome = $firstAttempt.Outcome
        first_last_step = $firstAttempt.Report.active_step
        first_stage = $firstAttempt.Stage
        first_wall_seconds = $firstAttempt.Seconds
        first_observed_reporters = $firstAttempt.Runtime.observed_reporters
        reused_images = $reusedCount
    }
}
try {
    $jobReport | ConvertTo-Json -Depth 32 | Set-Content -LiteralPath $reportFile -Encoding UTF8
    # Publish the exact job and the outputs named in its completed report.
    $deliverables = @($reportFile, (Join-Path $stage 'job.json'))
    foreach ($render in $jobReport.renders) {
        if ($render.file -cnotmatch '^[a-z0-9-]+--[a-z0-9-]+\.png$') { throw 'Unexpected render filename.' }
        $deliverables += (Get-Item -LiteralPath (Join-Path $stage $render.file)).FullName
    }
    $destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
    $parent = [IO.Path]::GetDirectoryName($destination.TrimEnd([char[]]@('\', '/')))
    $pending = Join-Path $parent ('.keyshot-delivery-' + [guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($pending) | Out-Null
    Copy-Item -LiteralPath $deliverables -Destination $pending
    [IO.Directory]::Move($pending, $destination)
}
catch {
    $attempt.Runtime.outcome = 'publish_failed'
    $attempt.Runtime.publish_error = $_.Exception.Message
    Write-KeyShotRuntime $stage $attempt.Runtime
    throw "KeyShot verified $($healthy.Count) images but could not publish them. See $stage. $($_.Exception.Message)"
}
foreach ($finished in @($attempt, $firstAttempt) | Where-Object { $_ }) {
    try { Remove-Item -LiteralPath (Join-Path $finished.Stage 'scene.bip') }
    catch { Write-Warning "Could not remove the staged BIP for this published job. $($_.Exception.Message)" }
}
[pscustomobject]@{
    OutputDirectory = $destination
    RenderCount = $healthy.Count
    ReusedCount = $reusedCount
    OriginalReusedCount = $originalReuseCount
    KeyShotWallSeconds = [Math]::Round($attempt.Seconds + $firstAttempt.Seconds, 2)
}
