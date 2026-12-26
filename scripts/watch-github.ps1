[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$')][string]$Repo,
    [int]$Interval = 60,
    [string]$AppFile = 'examples/task-board/preview.yaml',
    [switch]$Cloudflare,
    [switch]$Stop,
    [switch]$Once
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/env.ps1"
$name = $Repo.ToLowerInvariant().Replace('/', '@')
$lockPath = Join-Path $ProjectHome ".preview/watcher-$name.lock"
$stopPath = Join-Path $ProjectHome ".preview/watcher-$name.stop"
if ($Stop) {
    if (-not (Test-Path -LiteralPath $lockPath -PathType Leaf)) {
        Write-Output "No script watcher is running for $Repo."
        return
    }
    [System.IO.File]::WriteAllText($stopPath, 'stop')
    Write-Output "Stop requested for $Repo. The watcher will finish the current pass and shut down its tunnels."
    return
}
$watchLock = $null
Push-Location $ProjectHome
try {
    Assert-PreviewCluster
    # Hold one OS lock per repository. The handle closes even when the shell exits unexpectedly.
    try {
        $watchLock = [System.IO.FileStream]::new($lockPath, [System.IO.FileMode]::OpenOrCreate,
            [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::Read, 4096,
            [System.IO.FileOptions]::DeleteOnClose)
    } catch [System.IO.IOException] {
        throw "A watcher is already running for $Repo or its lock file is unavailable."
    }
    if (Test-Path -LiteralPath $stopPath -PathType Leaf) { Remove-Item -LiteralPath $stopPath }
    $options = @('--policy', 'config/policies/github-local.yaml', 'watch', '--repo', $Repo, '--local-github', '--app-file', $AppFile, '--interval', $Interval)
    if ($Cloudflare) {
        if ($Once) { throw 'Cloudflare sharing needs a continuously running watcher.' }
        & "$PSScriptRoot/install-cloudflared.ps1"
        $options += '--cloudflare'
    }
    if ($Once) { $options += '--once' }
    $options += @('--stop-file', $stopPath)
    python -u -m preview @options
    Assert-PreviewExit 'GitHub watcher'
} finally {
    if ($watchLock) {
        try {
            if (Test-Path -LiteralPath $stopPath -PathType Leaf) { Remove-Item -LiteralPath $stopPath }
        } finally { $watchLock.Dispose() }
    }
    Pop-Location
}
