function Get-KeyShotCrashReportProcess([string]$KeyShotDirectory) {
    $reporterExe = Join-Path $KeyShotDirectory 'crashreporter.exe'
    $desktopSession = [Diagnostics.Process]::GetCurrentProcess().SessionId
    Get-Process -Name crashreporter -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -eq $reporterExe -and $_.SessionId -eq $desktopSession
    }
}
