param(
  [ValidateSet('Preview', 'Install', 'Uninstall', 'Status')]
  [string]$Action = 'Preview'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$PowerShell = (Get-Command powershell.exe -ErrorAction Stop).Source
$AppScript = Join-Path $ProjectRoot 'scripts\start_local_app.ps1'
$DataScript = Join-Path $ProjectRoot 'scripts\run_data_maintenance.ps1'
$TaskNames = @('Wuziditu-App', 'Wuziditu-Data', 'Wuziditu-Data-StartupCheck')

function New-TaskAction($ScriptPath, $Mode) {
  $quotedScript = '"' + $ScriptPath + '"'
  $arguments = "-NoProfile -ExecutionPolicy Bypass -File $quotedScript -Mode $Mode"
  return New-ScheduledTaskAction -Execute $PowerShell -Argument $arguments -WorkingDirectory $ProjectRoot
}

function Get-TaskDefinitionPreview {
  @(
    [pscustomobject]@{
      Name = 'Wuziditu-App'
      Trigger = '用户登录时'
      Action = "$PowerShell -NoProfile -ExecutionPolicy Bypass -File `"$AppScript`""
      Policy = '失败后每 1 分钟重启，最多 5 次；不唤醒电脑；同名任务不并行'
    }
    [pscustomobject]@{
      Name = 'Wuziditu-Data'
      Trigger = '每天北京时间 03:30'
      Action = "$PowerShell -NoProfile -ExecutionPolicy Bypass -File `"$DataScript`" -Mode daily-update"
      Policy = '错过后下次可用时补跑；失败后每 1 分钟重试，最多 5 次；不唤醒电脑；同名任务不并行'
    }
    [pscustomobject]@{
      Name = 'Wuziditu-Data-StartupCheck'
      Trigger = '用户登录后约 2 分钟'
      Action = "$PowerShell -NoProfile -ExecutionPolicy Bypass -File `"$DataScript`" -Mode startup-check"
      Policy = '只校验或生成缺失初始快照，不重复近期采集；不唤醒电脑；同名任务不并行'
    }
  )
}

if ($Action -in @('Preview', 'Install')) {
  Write-Output '本机任务预览（不会在 Preview 中修改系统任务）：'
  Get-TaskDefinitionPreview | Format-Table -AutoSize | Out-String | Write-Output
}

if ($Action -eq 'Preview') { exit 0 }

if ($Action -eq 'Status') {
  $statusRows = foreach ($name in $TaskNames) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($task) {
      $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
      [pscustomobject]@{ Name = $name; State = $task.State; LastRun = $info.LastRunTime; NextRun = $info.NextRunTime; LastResult = $info.LastTaskResult }
    } else {
      [pscustomobject]@{ Name = $name; State = 'NotInstalled'; LastRun = $null; NextRun = $null; LastResult = $null }
    }
  }
  $statusRows | Format-Table -AutoSize
  exit 0
}

if ($Action -eq 'Uninstall') {
  foreach ($name in $TaskNames) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
  }
  Write-Output '已卸载 Wuziditu 本机任务（数据文件和数据库未删除）。'
  exit 0
}

$restartSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances Ignore -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
$dataSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances Ignore -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
$appAction = New-ScheduledTaskAction -Execute $PowerShell -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$AppScript`"" -WorkingDirectory $ProjectRoot
$dataAction = New-TaskAction $DataScript 'daily-update'
$startupAction = New-TaskAction $DataScript 'startup-check'
$appTrigger = New-ScheduledTaskTrigger -AtLogOn
$dataTrigger = New-ScheduledTaskTrigger -Daily -At (Get-Date -Hour 3 -Minute 30 -Second 0)
$startupTrigger = New-ScheduledTaskTrigger -AtLogOn -RandomDelay (New-TimeSpan -Minutes 2)

Register-ScheduledTask -TaskName 'Wuziditu-App' -Action $appAction -Trigger $appTrigger -Settings $restartSettings -Description '启动 Wuziditu 正式单机服务' -Force | Out-Null
Register-ScheduledTask -TaskName 'Wuziditu-Data' -Action $dataAction -Trigger $dataTrigger -Settings $dataSettings -Description '执行 Wuziditu 每日数据更新' -Force | Out-Null
Register-ScheduledTask -TaskName 'Wuziditu-Data-StartupCheck' -Action $startupAction -Trigger $startupTrigger -Settings $dataSettings -Description '登录后校验 Wuziditu 数据运行时状态' -Force | Out-Null
Write-Output '已安装 Wuziditu-App、Wuziditu-Data 和 Wuziditu-Data-StartupCheck。'
