# Summarizes the runs of a workflow in ROCm/pytorch-windows-ci: trigger, times, result, runner,
# and (with -WithLog) what the build's heartbeat printed: the machine, when it was booted, the
# license, and the last heartbeat line before the job ended or the runner was lost. Read only;
# nothing is changed.
#
# Run by hand from a clone of the repository (no workflow calls it). Needs the GitHub CLI (gh),
# logged in. The machine, boot time and license lines exist in the logs of builds that ran with
# the extended heartbeat of build_pytorch_rocm.py; older logs only have the last heartbeat line.
#
# Examples (PowerShell):
#   .\.github\scripts\summarize-runner-runs.ps1
#   .\.github\scripts\summarize-runner-runs.ps1 -Event schedule -Limit 40 -WithLog
param(
    [string]$Workflow = "windows-pytorch-rocm.yml",
    [string]$Repo = "ROCm/pytorch-windows-ci",
    [int]$Limit = 20,
    # Only runs started by this event (schedule, workflow_dispatch, repository_dispatch); all by default.
    [string]$Event = "",
    [switch]$WithLog
)

$listArgs = @("run", "list", "--repo", $Repo, "--workflow", $Workflow, "--limit", $Limit, "--json", "databaseId,displayTitle,event,status,conclusion,createdAt")
if ($Event) { $listArgs += @("--event", $Event) }
$runs = (gh @listArgs | ConvertFrom-Json)
$rows = foreach ($run in $runs) {
    $jobs = (gh api "repos/$Repo/actions/runs/$($run.databaseId)/jobs" | ConvertFrom-Json).jobs
    # The build job (its name starts with Build); a run with no such job (skipped) shows empty fields.
    $job = $jobs | Where-Object { $_.name -like "Build*" } | Select-Object -First 1
    $minutes = $null
    if ($job -and $job.started_at -and $job.completed_at) {
        $minutes = [math]::Round(([DateTime]$job.completed_at - [DateTime]$job.started_at).TotalMinutes, 1)
    }
    $row = [ordered]@{
        Run        = $run.databaseId
        Created    = ([DateTime]$run.createdAt).ToUniversalTime().ToString("MM-dd HH:mm") + "Z"
        Trigger    = $run.displayTitle -replace "^.* - ", ""
        Result     = "$($run.status)/$($run.conclusion)"
        JobMinutes = $minutes
        Runner     = if ($job) { $job.runner_name } else { "" }
    }
    if ($WithLog) {
        $log = ""
        # --allow-escape-sequences: the log has terminal color codes, which gh refuses to print otherwise
        if ($job -and $job.started_at) { $log = gh api "repos/$Repo/actions/jobs/$($job.id)/logs" --allow-escape-sequences 2>$null | Out-String }
        $get = { param($pattern) $m = [regex]::Match($log, $pattern); if ($m.Success) { $m.Groups[1].Value.Trim() } else { "" } }
        $row["Machine"]  = & $get "\[heartbeat\] machine ([^\r\n|]+)"
        $row["Booted"]   = & $get "booted ([^\r\n(]+)"
        $row["License"]  = & $get "\[heartbeat\] license: ([^\r\n]+)"
        $row["LastBeat"] = & $get "(?s).*\[heartbeat (\d\d:\d\d:\d\dZ?\][^\r\n]*)"
    }
    [pscustomobject]$row
}
$rows | Format-Table -AutoSize | Out-String -Width 300
