# Summarizes the runs of a workflow in ROCm/pytorch-windows-ci: trigger, times, result, runner,
# and (with -WithLog) the machine details the job printed. Read only; nothing is changed.
#
# Examples (PowerShell):
#   .\summarize-runner-runs.ps1 -Workflow runner-hello.yml
#   .\summarize-runner-runs.ps1 -Workflow runner-hello.yml -Limit 40 -WithLog
param(
    [string]$Workflow = "runner-hello.yml",
    [string]$Repo = "ROCm/pytorch-windows-ci",
    [int]$Limit = 20,
    [switch]$WithLog
)

$runs = (gh run list --repo $Repo --workflow $Workflow --limit $Limit --json databaseId,displayTitle,event,status,conclusion,createdAt | ConvertFrom-Json)
$rows = foreach ($run in $runs) {
    $jobs = (gh api "repos/$Repo/actions/runs/$($run.databaseId)/jobs" | ConvertFrom-Json).jobs
    $job = $jobs | Select-Object -First 1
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
        $log = gh run view $run.databaseId --repo $Repo --log 2>$null | Out-String
        $get = { param($pattern) $m = [regex]::Match($log, $pattern); if ($m.Success) { $m.Groups[1].Value.Trim() } else { "" } }
        $row["Boot"]    = & $get "LastBootUpTime\s*:\s*([^\r\n]+)"
        $row["Version"] = & $get "BuildNumber\s*:\s*([^\r\n]+)"
        $row["License"] = & $get "License Status:\s*([^\r\n]+)"
        $row["Expiry"]  = & $get "((?:The machine is permanently activated|will expire|Timebased)[^\r\n]*)"
        $row["LastBeat"] = & $get "(?s).*\[(?:hello|soak) ([^\]]+)\]"
    }
    [pscustomobject]$row
}
$rows | Format-Table -AutoSize | Out-String -Width 250
