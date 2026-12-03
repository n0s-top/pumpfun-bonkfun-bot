# Watch the newest bot log for a NEW trade-related line, then exit.
# Prints the matching line and exits 0 when found; prints NO_NEW_TRADE and exits
# after the internal wait cap so the caller can re-arm.
param([int]$MaxSeconds = 540)

$Repo = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $Repo "logs"
$pattern = 'Copy buy succeeded|Copy buy failed|Final PnL|Successfully exited position|Giving up on exiting'

$f = Get-ChildItem -Path $LogDir -Filter 'bot-smart-money-copy_*.log' |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $f) { Write-Output "NO_LOG"; exit 0 }

# Baseline: how many trade lines already exist.
$baseline = (Select-String -Path $f.FullName -Pattern $pattern -ErrorAction SilentlyContinue | Measure-Object).Count

$deadline = (Get-Date).AddSeconds($MaxSeconds)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    $newest = Get-ChildItem -Path $LogDir -Filter 'bot-smart-money-copy_*.log' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $newest) { continue }
    $matches = Select-String -Path $newest.FullName -Pattern $pattern -ErrorAction SilentlyContinue
    if (($matches | Measure-Object).Count -gt $baseline) {
        # Print only the lines beyond the baseline count.
        $matches | Select-Object -Skip $baseline | ForEach-Object { $_.Line }
        exit 0
    }
}
Write-Output "NO_NEW_TRADE"
exit 0