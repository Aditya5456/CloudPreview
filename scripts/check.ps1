[CmdletBinding()]
param([switch]$Cluster)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/env.ps1"
Push-Location $ProjectHome
try {
    ruff check src tests examples scripts/schema.py
    Assert-PreviewExit 'Lint'
    ruff format --check src tests examples scripts/schema.py
    Assert-PreviewExit 'Formatting'
    python -m pytest tests/unit -q
    Assert-PreviewExit 'Unit tests'
    foreach ($target in @('local','shared','external')) {
        kubectl kustomize "deploy/overlays/$target" | Out-Null
        Assert-PreviewExit "Rendering $target"
    }
    if ($Cluster) {
        Assert-PreviewCluster
        foreach ($target in @('local','shared','external')) {
            kubectl apply --dry-run=server -k "deploy/overlays/$target"
            Assert-PreviewExit "Validating $target"
        }
        $env:RUN_PREVIEW_CLUSTER = '1'
        python -m pytest tests/integration -q -s
        Assert-PreviewExit 'Local integration checks'
    }
} finally {
    Pop-Location
}
