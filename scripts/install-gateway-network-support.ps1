param([Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$ExpectedBrokerSha256)
$ErrorActionPreference='Stop'
$resultPath='D:\MinecraftImportWork\gateway-network-upgrade-result.json'
$result=[ordered]@{success=$false;outboundExemptionsAdded=$false;gameProcessesStopped=0}
try {
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $principal=[Security.Principal.WindowsPrincipal]::new($identity)
    if(-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Administrator rights are required to update the existing protected broker'}
    $source=Join-Path $PSScriptRoot 'import-network-broker.ps1'
    $destination=Join-Path $env:ProgramFiles 'MinecraftImportBroker\import-network-broker.ps1'
    $workerConfig='D:\MinecraftImportWork\worker-config.json'
    foreach($path in @($source,$destination,$workerConfig)){
        $item=Get-Item -LiteralPath $path -Force
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Unexpected broker/configuration path'}
    }
    if((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ExpectedBrokerSha256){throw 'Reviewed broker source changed'}
    $tokens=$null;$errors=$null
    [Management.Automation.Language.Parser]::ParseFile($source,[ref]$tokens,[ref]$errors)|Out-Null
    if($errors.Count){throw 'The new broker source did not parse'}
    $config=Get-Content -LiteralPath $workerConfig -Raw | ConvertFrom-Json
    if($config.backend -ne 'windows-appcontainer-v1' -or $config.active_process_limit -ne 1 -or $config.production_firewall_verified -ne $true){throw 'Existing production containment is not verified'}
    $panelConfig=Get-Content -LiteralPath 'D:\MinecraftStartPanel\config.json' -Raw | ConvertFrom-Json
    if($panelConfig.gateway_default_enabled -ne $true){throw 'All imported servers must use authenticated entries before restricting dedicated runtimes'}
    foreach($runtime in $config.runtimes.PSObject.Properties){
        $outbound=Get-NetFirewallRule -Name ('MinecraftImport-'+$runtime.Name+'-BlockOutbound') -ErrorAction Stop
        $program=$outbound | Get-NetFirewallApplicationFilter
        if($outbound.Enabled.ToString() -ne 'True' -or $outbound.Action.ToString() -ne 'Block' -or $outbound.Direction.ToString() -ne 'Outbound' -or $program.Program -ne $runtime.Value){throw 'Dedicated Java outbound containment differs from its verified registration'}
    }
    $task=Get-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -TaskPath '\' -ErrorAction SilentlyContinue
    $expectedExecute=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $expectedArguments='-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+$destination+'"'
    if($task -and ($task.Description -ne 'Minecraft importer registered AppContainer inbound loopback broker' -or $task.Principal.UserId -notin @('SYSTEM','S-1-5-18') -or $task.Actions.Execute -ne $expectedExecute -or $task.Actions.Arguments -ne $expectedArguments)){throw 'The existing protected task identity differs from the reviewed task'}
    . (Join-Path $PSScriptRoot 'gateway-network-policy.ps1')
    $inboundRules=@(Set-MinecraftGatewayInboundPolicy -Runtimes $config.runtimes)
    $result.loopbackOnlyInboundRules=$inboundRules
    $stamp=Get-Date -Format 'yyyyMMdd-HHmmss'
    $brokerBackup=$destination+'.before-gateway-'+$stamp
    $configBackup=$workerConfig+'.before-gateway-'+$stamp
    Copy-Item -LiteralPath $destination -Destination $brokerBackup
    Copy-Item -LiteralPath $workerConfig -Destination $configBackup
    $owners=@(Get-CimInstance Win32_Process | Where-Object {$_.Name -in @('powershell.exe','pwsh.exe') -and $_.CommandLine -and $_.CommandLine.Contains($destination)})
    $ownerIds=@($owners.ProcessId)
    $helpers=@(Get-CimInstance Win32_Process -Filter "Name='CheckNetIsolation.exe'" | Where-Object {$_.ParentProcessId -in $ownerIds -and $_.CommandLine -match 'LoopbackExempt -is -p=S-1-15-2-'})
    if($task){Stop-ScheduledTask -TaskName $task.TaskName}
    foreach($helper in $helpers){
        $current=Get-CimInstance Win32_Process -Filter ('ProcessId='+$helper.ProcessId) -ErrorAction SilentlyContinue
        if($current -and $current.CreationDate -eq $helper.CreationDate -and $current.Name -eq 'CheckNetIsolation.exe' -and $current.ParentProcessId -eq $helper.ParentProcessId){Stop-Process -Id $current.ProcessId}
    }
    Copy-Item -LiteralPath $source -Destination $destination -Force
    if((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant() -ne $ExpectedBrokerSha256){throw 'Installed broker hash mismatch'}
    if(-not $task){
        $action=New-ScheduledTaskAction -Execute $expectedExecute -Argument $expectedArguments
        $trigger=New-ScheduledTaskTrigger -AtStartup
        $service=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
        $settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        $task=Register-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -Action $action -Trigger $trigger -Principal $service -Settings $settings -Description 'Minecraft importer registered AppContainer inbound loopback broker'
        $taskCreated=$true;$result.backgroundTaskRestored=$true
    }
    Start-ScheduledTask -TaskName $task.TaskName
    $started=Get-Date
    do {
        $task=Get-ScheduledTask -TaskName $task.TaskName
        if($task.State.ToString() -eq 'Running'){break}
        Start-Sleep -Milliseconds 250
    } while(((Get-Date)-$started).TotalSeconds -lt 15)
    if($task.State.ToString() -ne 'Running'){throw 'Updated broker did not remain running'}
    Start-Sleep -Seconds 3
    if((Get-ScheduledTask -TaskName $task.TaskName).State.ToString() -ne 'Running'){throw 'Updated broker exited during startup'}
    # This capability flag is set only after installing the reviewed protected
    # broker. It does not alter existing authentication or firewall allowlists.
    $latest=Get-Content -LiteralPath $workerConfig -Raw | ConvertFrom-Json
    $latest | Add-Member -NotePropertyName gateway_backend_support -NotePropertyValue 'windows-appcontainer-gateway-v1' -Force
    $temporary=$workerConfig+'.gateway-upgrade.tmp'
    $latest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $temporary -Encoding UTF8
    Move-Item -LiteralPath $temporary -Destination $workerConfig -Force
    $verified=Get-Content -LiteralPath $workerConfig -Raw | ConvertFrom-Json
    if($verified.gateway_backend_support -ne 'windows-appcontainer-gateway-v1'){throw 'Gateway containment capability was not saved'}
    $result.success=$true;$result.brokerSha256=$ExpectedBrokerSha256
} catch {
    $result.errorType=$_.Exception.GetType().FullName
    $result.message=$_.Exception.Message
    if($brokerBackup -and (Test-Path -LiteralPath $brokerBackup)){
        try {
            Stop-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -ErrorAction SilentlyContinue
            Copy-Item -LiteralPath $brokerBackup -Destination $destination -Force
            if($configBackup -and (Test-Path -LiteralPath $configBackup)){Copy-Item -LiteralPath $configBackup -Destination $workerConfig -Force}
            if($taskCreated){Unregister-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -Confirm:$false}
            else{Start-ScheduledTask -TaskName 'MinecraftImportNetworkBroker'}
            $result.rolledBack=$true
        } catch {$result.rolledBack=$false}
    }
} finally {
    $result | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $resultPath -Encoding UTF8
}
if(-not $result.success){exit 1}
