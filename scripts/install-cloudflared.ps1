[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$tools = Join-Path (Split-Path -Parent $PSScriptRoot) '.tools'
New-Item -ItemType Directory -Path $tools -Force | Out-Null
$binary = Join-Path $tools 'cloudflared.exe'
$version = '2026.12.2'
$expected = '6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264'
if (-not (Test-Path -LiteralPath $binary)) {
    $temp = Join-Path $tools ([System.IO.Path]::GetRandomFileName())
    try {
        $uri = "https://github.com/cloudflare/cloudflared/releases/download/$version/cloudflared-windows-amd64.exe"
        Invoke-WebRequest -Uri $uri -OutFile $temp -UseBasicParsing
        if ((Get-FileHash -LiteralPath $temp -Algorithm SHA256).Hash -ne $expected) {
            throw 'Unexpected cloudflared download checksum.'
        }
        Move-Item -LiteralPath $temp -Destination $binary
    } finally {
        if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp }
    }
}
if ((Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash -ne $expected) {
    throw "Expected the pinned cloudflared $version in .tools. Check the existing binary."
}
& $binary --version
if ($LASTEXITCODE -ne 0) { throw 'Cannot start cloudflared.' }
