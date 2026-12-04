# Full resolver playback run (auto-play), logs the spoken order for checking.
# Usage: powershell -ExecutionPolicy Bypass -File tools\run_full_playback_test.ps1
$ErrorActionPreference = 'Stop'

$root = (Resolve-Path '.').Path
$lib = (Resolve-Path 'vendor\release\resolver\lib').Path + '\*'
$cls = (Resolve-Path 'build\p3\classes').Path
$xml = (Get-ChildItem -Filter 'USTCPC*.xml' | Select-Object -First 1).Name

Remove-Item 'logs\*' -ErrorAction SilentlyContinue

$env:AUDIO_AUTO_GAP_MS = '0'
$p = Start-Process -FilePath 'java' -ArgumentList @(
    '-Dfile.encoding=UTF-8',
    '-cp', "$cls;$lib",
    'org.icpc.tools.resolver.Resolver',
    $xml,
    '--singleStep', '10000',
    '--zone-beats', 'build\zone-beats.txt',
    '--audio-manifest', 'build\audio-cues.tsv',
    '--auto-play'
) -WorkingDirectory $root -PassThru -RedirectStandardOutput 'build\probe\full.out' -RedirectStandardError 'build\probe\full.err'

Start-Sleep -Seconds 10
Add-Type -AssemblyName Microsoft.VisualBasic, System.Windows.Forms
try { [Microsoft.VisualBasic.Interaction]::AppActivate($p.Id) | Out-Null } catch {}
Start-Sleep -Milliseconds 500
[System.Windows.Forms.SendKeys]::SendWait(' ')

for ($i = 0; $i -lt 240; $i++) {
    Start-Sleep -Seconds 5
    if ($p.HasExited) { break }
    $log = Get-ChildItem logs -Filter *.log -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
    if ($log) {
        $paused = Get-Content $log.FullName -Encoding UTF8 | Select-String -Pattern 'Paused at 358' | Select-Object -First 1
        if ($paused) { Start-Sleep -Seconds 5; break }
    }
}
if (-not $p.HasExited) { $p.Kill() }
Remove-Item Env:AUDIO_AUTO_GAP_MS

$log = Get-ChildItem logs -Filter *.log | Sort-Object LastWriteTime | Select-Object -Last 1
Get-Content $log.FullName -Encoding UTF8 | Select-String -Pattern '\[audio-wait\]' | ForEach-Object { $_.Line.Substring(11).Trim() } |
    Set-Content 'build\probe\playback-order.txt' -Encoding UTF8
$n = (Get-Content 'build\probe\playback-order.txt' | Measure-Object -Line).Lines
Write-Output ("playback lines: " + $n)
