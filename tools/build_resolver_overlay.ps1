# Build the P3 Java overlay for the ICPC resolver (no Ant required).
#
# Compiles only the patched Resolver classes + the new audio package + the CJK-font-aware
# ICPCFont into build\p3\classes. Runtime puts that directory BEFORE the official lib, so our
# classes shadow the ones inside resolver.jar / presentations.jar.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File tools\build_resolver_overlay.ps1
#   powershell -ExecutionPolicy Bypass -File tools\build_resolver_overlay.ps1 -LibDir vendor\release\resolver\lib
#
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads .ps1 as ANSI unless it has a BOM,
#       and UTF-8 Chinese text then breaks the parser.
param(
    [string]$LibDir = "vendor\release\resolver\lib",
    [string]$SrcDir = "vendor\icpctools-main\Resolver\src\org\icpc\tools\resolver",
    [string]$OutDir = "build\p3\classes"
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path $LibDir)) {
    throw "Missing $LibDir. Download the official resolver release first and extract it there."
}
if (-not (Test-Path $SrcDir)) {
    throw "Missing sources at $SrcDir (need vendor\icpctools-main)."
}

$lib = (Resolve-Path $LibDir).Path + '\*'
Remove-Item -Recurse -Force $OutDir -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $OutDir | Out-Null

$files = @(
    "$SrcDir\audio\AudioCueTable.java",
    "$SrcDir\audio\AudioPlayer.java",
    "$SrcDir\audio\StepDumper.java",
    "$SrcDir\audio\StepBeats.java",
    "$SrcDir\audio\PenaltyStep.java",
    "$SrcDir\Resolver.java",
    "vendor\icpctools-main\ContestModel\src\org\icpc\tools\contest\model\resolver\ResolverLogic.java",
    "vendor\icpctools-main\ContestModel\src\org\icpc\tools\contest\model\resolver\ResolutionControl.java",
    "$SrcDir\ResolverUI.java",
    "vendor\icpctools-main\PresContest\src\org\icpc\tools\presentation\contest\internal\ICPCFont.java",
    "vendor\icpctools-main\PresContest\src\org\icpc\tools\presentation\contest\internal\scoreboard\AbstractScoreboardPresentation.java"
)

# javac on a UTF-8 console: force UTF-8 source encoding
& javac -encoding UTF-8 -nowarn -cp $lib -d $OutDir @files
if ($LASTEXITCODE -ne 0) { throw "javac failed with exit code $LASTEXITCODE" }

$n = (Get-ChildItem $OutDir -Recurse -Filter *.class | Measure-Object).Count
Write-Host "[build] javac -> $OutDir"
Write-Host "[build] done, $n class files"
Write-Host ""
Write-Host "Run (classes MUST come before lib):"
Write-Host "  set ICPC_FONT=%WINDIR%\Fonts\simhei.ttf"
Write-Host "  java -cp `"$OutDir;$lib`" org.icpc.tools.resolver.Resolver <contest.xml> --singleStep 10000 --audio-manifest build\audio-cues.tsv"
Write-Host ""
Write-Host "Dump steps only:"
Write-Host "  java -cp `"$OutDir;$lib`" org.icpc.tools.resolver.Resolver <contest.xml> --singleStep 10000 --dump-steps build\steps.tsv"
Write-Host "Audio self-test:"
Write-Host "  java -cp `"$OutDir;$lib`" org.icpc.tools.resolver.audio.AudioPlayer build\audio-cues.tsv 3"
