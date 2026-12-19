# Run from the homework-03-replication directory after both read tests.
$ErrorActionPreference = 'Stop'
function Invoke-Compose {
    docker compose @args
    if ($LASTEXITCODE -ne 0) { throw "Compose failed: $args" }
}

if (Test-Path results/ack.txt) { throw "Use a fresh project and results directory" }
if (!(Test-Path results/api.json)) { throw "Run read tests first" }
$writer = Invoke-Compose run -d bench write
$deadline = (Get-Date).AddSeconds(60)
do {
    Start-Sleep -Milliseconds 250
    if ((Get-Date) -gt $deadline) { throw "Writer not ready. Check docker logs $writer" }
} until ((Test-Path results/ack.txt) -and (Get-Content results/ack.txt).Count -ge 500)

Invoke-Compose kill -s SIGKILL primary
if ((Invoke-Compose ps --status running --services) -contains 'primary') {
    throw 'Old primary must be stopped before promotion'
}
$code = docker wait $writer
if ($code -ne '0' -or !(Test-Path results/disconnect.json)) {
    throw "Check docker logs $writer"
}
Invoke-Compose run --rm bench recover
$state = Get-Content results/recovery.json -Raw | ConvertFrom-Json
$env:WRITER = $state.writer
$env:READERS = $state.reader
Invoke-Compose up -d --no-deps --wait api
Invoke-Compose run --rm bench smoke
Invoke-Compose stop baseline
if ($state.missing.Count) { throw 'Acknowledged rows missing. See recovery.json' }
