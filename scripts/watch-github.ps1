[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Repo,
    [int]$Interval = 60,
    [string]$AppFile = 'examples/task-board/preview.yaml',
    [switch]$Once
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/env.ps1"
Push-Location $ProjectHome
try {
    Assert-PreviewCluster
    $options = @('--policy', 'config/policies/github-local.yaml', 'watch', '--repo', $Repo, '--local-github', '--app-file', $AppFile, '--interval', $Interval)
    if ($Once) { $options += '--once' }
    python -u -m preview @options
    Assert-PreviewExit 'GitHub watcher'
} finally {
    Pop-Location
}
