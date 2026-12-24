#Requires -Version 5.1
$ErrorActionPreference = "Stop"

# Run from this script's own folder so it can be launched from anywhere
Set-Location $PSScriptRoot

# ── User settings ────────────────────────────────────────────────────────────
# Add input folders (quotes handle spaces in paths):
# "E:\Xtreme_Programming\Introduction Writer AI\Crack Generation - Civil",
# "E:\Xtreme_Programming\Introduction Writer AI\Crack Generation - Graphics",
# "E:\Xtreme_Programming\Introduction Writer AI\Defects Generation - Civil",
# "E:\Xtreme_Programming\Introduction Writer AI\Graphs for Cracks"
# "E:\Xtreme_Programming\Introduction Writer AI\Debug\01",
# "E:\Xtreme_Programming\Introduction Writer AI\Debug\02",
# "E:\Xtreme_Programming\Introduction Writer AI\Debug\03",
# "E:\Xtreme_Programming\Introduction Writer AI\Debug\04",
# "E:\Xtreme_Programming\Introduction Writer AI\Debug\06"
$Inputs = @(
"E:\Xtreme_Programming\Introduction Writer AI\Crack Generation - Civil",
"E:\Xtreme_Programming\Introduction Writer AI\Crack Generation - Graphics",
"E:\Xtreme_Programming\Introduction Writer AI\Defects Generation - Civil",
"E:\Xtreme_Programming\Introduction Writer AI\Graphs for Cracks"
)
$OutDir      = "E:\Xtreme_Programming\Introduction Writer AI"
$GrobidUrl   = "http://localhost:8070"
$MdDraft     = "draft_introduction.md"
$NJobs       = 4
$ExtraFlags  = @("--parquet","--debug-dump-tei")  # add: "--strict-intro","--grobid-concurrency","2"

# If your script is elsewhere, set the path here:
$PyScript = "extract_intros_grobid_parallel.py"

# ── Sanity checks ───────────────────────────────────────────────────────────
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Error "python not found in PATH"
}
if (-not (Test-Path $PyScript)) {
  Write-Error "Cannot find $PyScript"
}

# Optional: check GROBID is alive
try {
  $alive = Invoke-WebRequest -Uri "$GrobidUrl/api/isalive" -UseBasicParsing -TimeoutSec 3
} catch {
  Write-Warning "GROBID not responding at $GrobidUrl (continuing anyway)"
}

# Ensure output directory exists
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# ── Build and run ───────────────────────────────────────────────────────────
$ArgsList = @(
  "--inputs"
) + $Inputs + @(
  "--outdir", $OutDir,
  "--grobid-url", $GrobidUrl,
  "--md-draft", $MdDraft,
  "--n-jobs", $NJobs
) + $ExtraFlags

Write-Host "Running:"
Write-Host "python $PyScript $($ArgsList -join ' ')"
& python $PyScript @ArgsList
