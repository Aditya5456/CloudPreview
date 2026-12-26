[CmdletBinding()]
param([switch]$Close)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/env.ps1"
Push-Location $ProjectHome
try {
    Assert-PreviewCluster
    if ($Close) {
        foreach ($number in @(42,43,44)) {
            python -m preview close $number
            Assert-PreviewExit "Closing demo $number"
        }
    } else {
        python -m preview open 42 --file examples/task-board/preview.yaml --sha ab1cd234
        Assert-PreviewExit 'Opening the full stack'
        python -m preview open 43 --file examples/task-board/postgres.yaml --sha e9a6ff01
        Assert-PreviewExit 'Opening the database example'
        python -m preview open 44 --file examples/hello/preview.yaml --sha 52fa710d
        Assert-PreviewExit 'Opening the single-container example'
        Write-Output 'Open http://localhost:8080/ to review all three examples.'
    }
} finally {
    Pop-Location
}
