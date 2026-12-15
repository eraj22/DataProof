# Final comparison on the held-out set: 60 tasks, 10 unique tables, three repeats.
# Needs GROQ_API_KEY in this window and the CSV files in data/dsbench_holdout.
#
# Safe to stop with Ctrl+C at any time: run it again and it continues where it stopped.
# When Groq's token limit is reached it waits and continues by itself; a refused request is never scored.
# Groq's free tier allowed 100 requests a day for this model in December 2026, so after E3 the
# fairer E2 first runs on the 20 unanswerable questions only (about 60 requests). The full
# E2_codegen_clarify run reuses those replies.
# E3, E2_codegen_clarify and E5_no_contract call Groq, about one day each on the free tier. The other
# E5 configurations reuse E3's saved replies and take seconds, so they run straight after E3.
# The original E2 (no clarification option) is optional because it costs another day:
#   powershell -ExecutionPolicy Bypass -File experiments\run_final.ps1 -IncludeOriginalE2
# Do not change dataproof/*.py after the first run: the results would no longer be held-out.

param([switch]$IncludeOriginalE2)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$manifest = "data/dsbench_holdout/manifest.json"
$out = "results/holdout"
New-Item -ItemType Directory -Force $out | Out-Null

$modes = @("E1", "E3", "E5_no_verifier", "E5_same_engine_verifier", "E5_no_abstention", "E5_no_repair",
           "E2_codegen_clarify_unanswerable", "E2_codegen_clarify", "E5_no_contract")
if ($IncludeOriginalE2) { $modes += "E2_codegen" }
foreach ($mode in $modes) {
    $file = "$out/$mode.json"
    if (Test-Path $file) { Write-Host "skip $mode (finished)"; continue }
    Write-Host "running $mode"
    if ($mode -eq "E2_codegen_clarify_unanswerable") {
        python experiments/run_eval.py --manifest $manifest --mode E2_codegen_clarify --only unanswerable --split test --repeats 3 --output $file
    } else {
        python experiments/run_eval.py --manifest $manifest --mode $mode --split test --repeats 3 --output $file
    }
    if ($LASTEXITCODE -ne 0) { Write-Host "Stopped. Run this script again later to continue."; exit 1 }
    if ($mode -eq "E2_codegen_clarify_unanswerable") { python experiments/analyze_final.py }
}
python experiments/analyze_final.py
