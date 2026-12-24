#Requires -Version 5.1
$ErrorActionPreference = "Stop"

# Run from this script's own folder so it can be launched from anywhere
Set-Location $PSScriptRoot

# ── User settings ────────────────────────────────────────────────────────────
# Parent directory that contains "<Name> (introductions)" folders:
$OutDir     = "E:\Xtreme_Programming\Introduction Writer AI"

# Name of the draft file to create in each folder
$MdDraft    = "introduction_draft_flexcite.md"

# Optional: restrict to a subset of base folder names (without the "(introductions)" suffix).
# Example: @("Crack Generation - Civil","Crack Generation - Graphics")
# Leave empty (@()) to process all
$Inputs     = @()

# Maximum words in the assembled draft
$MaxWords   = 2000 #900

# NEW: LLM synthesis options
$Synthesize     = $true   # set $false if you want to disable
$LlmProvider    = "openai"  # "openai" or "anthropic"
$LlmModel       = "gpt-4.1-mini" # LLM model name
$LlmMaxTokens   = 1200 # Maximum number of tokens for the LLM
$LlmTemperature = 0.2 # 0.0 to 1.0, lower is more deterministic
$Mode          = "mapreduce"   # or "single"
$ShardWords    = 2500
$MapWords      = 700
$ReduceWords   = 600
$Runs          = 3
$Seed          = "None"  # for reproducibility
$Fallback_cites = $true # If true, fall back to keeping all citations if not enough are found

# Path to the script (adjust if not in same folder)
$PyScript   = "build_folders_drafts_tight_cite.py"  # build_folders_drafts_tight_cite.py | build_folder_drafts_flex_cite.py 

# ── Sanity checks ───────────────────────────────────────────────────────────
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Error "python not found in PATH"
}
if (-not (Test-Path $PyScript)) {
  Write-Error "Cannot find $PyScript"
}

# Ensure output directory exists
if (-not (Test-Path $OutDir)) {
  Write-Error "OutDir not found: $OutDir"
}

# ── Build and run ───────────────────────────────────────────────────────────
$ArgsList = @(
  "--outdir", $OutDir,
  "--md-draft", $MdDraft,
  "--max-words", $MaxWords
)

if ($Inputs.Count -gt 0) {
  $ArgsList += @("--inputs") + $Inputs
}
$ArgsList += @("--mode", $Mode, "--shard-words", $ShardWords, "--map-words", $MapWords, "--reduce-words", $ReduceWords,
               "--runs", $Runs, "--seed", $Seed)

# Only the tight-cite script accepts --fallback-cites
if ((Split-Path $PyScript -Leaf) -eq "build_folders_drafts_tight_cite.py") {
  $ArgsList += @("--fallback-cites", $Fallback_cites)
}

# Add new synthesis args
if ($Synthesize) {
  $ArgsList += "--synthesize"
  $ArgsList += @("--llm-provider", $LlmProvider)
  $ArgsList += @("--llm-model", $LlmModel)
  $ArgsList += @("--llm-max-tokens", $LlmMaxTokens)
  $ArgsList += @("--llm-temperature", $LlmTemperature)
}

Write-Host "Running:"
Write-Host "python $PyScript $($ArgsList -join ' ')"
& python $PyScript @ArgsList