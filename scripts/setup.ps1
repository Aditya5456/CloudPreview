[CmdletBinding()]
param([string]$Python = '', [switch]$SkipBuild)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/env.ps1"
Push-Location $ProjectHome
try {
    foreach ($tool in @('docker','kubectl')) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Install $tool before setup." }
    }
    $engine = docker info --format '{{.OSType}}'
    if ($engine -ne 'linux') { throw 'Start Docker Desktop in Linux containers mode and resume the engine.' }
    New-Item -ItemType Directory -Force -Path .tools,.preview | Out-Null
    $k3d = Join-Path $ProjectHome '.tools/k3d.exe'
    if (-not (Test-Path -LiteralPath $k3d)) {
        Invoke-WebRequest -Uri 'https://github.com/k3d-io/k3d/releases/download/v5.9.0/k3d-windows-amd64.exe' -OutFile $k3d
    }
    if ((Get-FileHash -LiteralPath $k3d -Algorithm SHA256).Hash -ne '49D0B9C796F5B8BA6F58A1DD5469E8B7B34BF9B6CE9078633EEDB2789680A034') {
        throw 'Unexpected k3d checksum. Check the local binary before proceeding.'
    }
    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        if (-not $Python) {
            $localPython = Join-Path $env:USERPROFILE '.local/bin/python3.12.exe'
            $Python = if (Test-Path -LiteralPath $localPython) { $localPython } else { 'python' }
        }
        & $Python -m venv .venv
        Assert-PreviewExit 'Creating Python environment'
    }
    & .\.venv\Scripts\python.exe -c "import sys;assert sys.version_info >= (3,12), 'Use Python 3.12 or newer'"
    Assert-PreviewExit 'Python version'
    & .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements-dev.txt
    Assert-PreviewExit 'Installing dependencies'
    $clusters = & $k3d cluster list -o json | ConvertFrom-Json
    Assert-PreviewExit 'Listing local clusters'
    $existing = $clusters | Where-Object { $_.name -eq 'pr-preview' }
    if (-not $existing) {
        & $k3d cluster create pr-preview --api-port '127.0.0.1:16552' --port '127.0.0.1:8080:80@loadbalancer' --kubeconfig-update-default=false --kubeconfig-switch-context=false --timeout 300s
        Assert-PreviewExit 'Creating k3d cluster'
    } elseif (-not (Test-Path -LiteralPath $env:KUBECONFIG)) {
        throw 'An existing pr-preview cluster has no workspace kubeconfig. Verify ownership before reconnecting.'
    } elseif ($existing.serversRunning -eq 0) {
        & $k3d cluster start pr-preview
        Assert-PreviewExit 'Starting k3d cluster'
    }
    $config = & $k3d kubeconfig get pr-preview
    Assert-PreviewExit 'Reading k3d configuration'
    $config | Set-Content -LiteralPath $env:KUBECONFIG -Encoding utf8
    Assert-PreviewCluster
    kubectl wait --for=condition=Ready nodes --all --timeout=120s
    Assert-PreviewExit 'Waiting for the local node'
    if (-not $SkipBuild) {
        $images = [ordered]@{
            'preview/platform:dev' = '.'
            'preview/hello:dev' = 'examples/hello'
            'preview/task-board:dev' = 'examples/task-board'
        }
        foreach ($tag in $images.Keys) {
            docker build --tag $tag $images[$tag]
            Assert-PreviewExit "Building $tag"
        }
        & $k3d image import -c pr-preview preview/platform:dev preview/hello:dev preview/task-board:dev
        Assert-PreviewExit 'Importing images'
    }
    kubectl apply -k deploy/overlays/local
    Assert-PreviewExit 'Installing gateway'
    if ($existing -and -not $SkipBuild) {
        kubectl -n preview-system rollout restart deployment/preview-gateway
        Assert-PreviewExit 'Refreshing gateway image'
    }
    kubectl -n preview-system rollout status deployment/preview-gateway --timeout=120s
    Assert-PreviewExit 'Waiting for gateway'
    $until = (Get-Date).AddSeconds(120)
    do {
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8080/_platform/ready' -TimeoutSec 4
            if ($health.ready) { break }
        } catch { Start-Sleep -Seconds 2 }
    } while ((Get-Date) -lt $until)
    if (-not $health.ready) { throw 'Gateway did not start. Check Traefik and port 8080.' }
    python -m preview resume
    Assert-PreviewExit 'Recovering interrupted operations'
    Write-Output 'Dashboard ready at http://localhost:8080/'
} finally {
    Pop-Location
}
