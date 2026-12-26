# Dot-source from the project folder for interactive use.
$ProjectHome = Split-Path -Parent $PSScriptRoot
$env:KUBECONFIG = Join-Path $ProjectHome '.preview/kubeconfig.yaml'
$env:PYTHONPATH = Join-Path $ProjectHome 'src'
$env:PYTHONUTF8 = '1'
$env:PATH = "$ProjectHome\.tools;$ProjectHome\.venv\Scripts;$env:PATH"

function Assert-PreviewExit {
    param([string]$Operation)
    if ($LASTEXITCODE -ne 0) { throw "$Operation failed with exit code $LASTEXITCODE" }
}

function Assert-PreviewCluster {
    if (-not (Test-Path -LiteralPath $env:KUBECONFIG)) { throw 'Run scripts/setup.ps1 first.' }
    $context = kubectl config current-context
    Assert-PreviewExit 'Reading local cluster context'
    if ($context -ne 'k3d-pr-preview') { throw 'Expected the dedicated k3d-pr-preview context.' }
    $endpoint = kubectl config view --minify -o 'jsonpath={.clusters[0].cluster.server}'
    if ($endpoint -notmatch '^https://(127\.0\.0\.1|localhost):16552$') { throw 'Unexpected preview cluster endpoint.' }
}
