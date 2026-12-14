# Live tail of the lock log. Green = ACCEPTED, Red = REFUSED, Yellow = staged, Magenta = threshold witness, Gray = reads.
$log = Join-Path $PSScriptRoot 'lock_log.jsonl'
Write-Host "LOCK LOG - live tail of $log" -ForegroundColor Cyan
Write-Host "(each line starts with a summary; full verbatim records are in the file)" -ForegroundColor DarkGray
Get-Content -LiteralPath $log -Wait | ForEach-Object {
  if ($_ -match '"outcome": "REFUSED"') { Write-Host $_ -ForegroundColor Red }
  elseif ($_ -match '"outcome": "ACCEPTED"') { Write-Host $_ -ForegroundColor Green }
  elseif ($_ -match '"event": "threshold_witness"') { Write-Host $_ -ForegroundColor Magenta }
  elseif ($_ -match '"event": "staged"') { Write-Host $_ -ForegroundColor Yellow }
  else { Write-Host $_ -ForegroundColor Gray }
}
