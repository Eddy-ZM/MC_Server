param([switch]$EnableProductionFirewall)
$setupSuccess=$false
$setupErrorType=$null
try {
$ErrorActionPreference='Stop'
$root='D:\MinecraftImportWork'
$configPath=Join-Path $root 'worker-config.json'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$isAdmin=([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if($EnableProductionFirewall -and -not $isAdmin){throw 'Production network containment requires administrator firewall permission.'}
if((Test-Path -LiteralPath $root) -and ((Get-Item -LiteralPath $root).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'The import root must not be a reparse point.'}
New-Item -ItemType Directory -Force -Path $root,(Join-Path $root 'jobs'),(Join-Path $root 'runtimes') | Out-Null
& icacls.exe $root /inheritance:r /grant:r "*${sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if($LASTEXITCODE -ne 0){throw 'Cannot secure the import worker directory.'}
$definitions=[ordered]@{
    java8='C:\Program Files\Java\jre1.8.0_513'
    java17=(Join-Path $env:USERPROFILE '.jabba\jdk\temurin@17.0')
    java21='C:\Program Files\Java\jdk-21.0.10'
    java25=(Join-Path $env:USERPROFILE '.jabba\jdk\temurin@25.0')
}
$runtimes=[ordered]@{}
foreach($name in $definitions.Keys){
    $source=$definitions[$name]
    if(-not(Test-Path -LiteralPath (Join-Path $source 'bin\java.exe') -PathType Leaf)){continue}
    $target=Join-Path (Join-Path $root 'runtimes') $name
    if(Test-Path -LiteralPath $target){
        if((Get-Item -LiteralPath $target).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'A runtime target is a reparse point.'}
    } else {
        New-Item -ItemType Directory -Path $target | Out-Null
        Get-ChildItem -LiteralPath $source -Force | Copy-Item -Destination $target -Recurse -Force
    }
    $sourceJava=Join-Path $source 'bin\java.exe'
    $targetJava=Join-Path $target 'bin\java.exe'
    if((Get-FileHash -LiteralPath $sourceJava -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $targetJava -Algorithm SHA256).Hash){throw 'A copied trusted Java executable differs from its installed source.'}
    $runtimes[$name]=$targetJava
}
if(-not $runtimes.Contains('java17') -or -not $runtimes.Contains('java21')){throw 'Trusted Java 17 and 21 runtimes are required.'}
$firewallVerified=$false
if($EnableProductionFirewall){
    # Java's toRealPath uses FindFirstFile for every path component. Directory-
    # only RX permits directory names/attributes, never private file contents.
    # It is not inherited by any directory or file below the drive root.
    & icacls.exe 'D:\' /grant '*S-1-15-2-1:RX' /Q | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Cannot grant AppContainer drive-root attribute/traverse access.'}
    foreach($name in $runtimes.Keys){
        $ruleName="MinecraftImport-$name-BlockOutbound"
        $program=$runtimes[$name]
        $existing=Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
        if($existing){
            if($existing.Description -ne 'Minecraft importer AppContainer dedicated runtime outbound deny'){throw 'A firewall rule name belongs to another configuration.'}
            Set-NetFirewallRule -Name $ruleName -Enabled True -Direction Outbound -Action Block -Profile Any -Program $program | Out-Null
        } else {
            New-NetFirewallRule -Name $ruleName -DisplayName "Minecraft import $name outbound isolation" -Description 'Minecraft importer AppContainer dedicated runtime outbound deny' -Enabled True -Direction Outbound -Action Block -Profile Any -Program $program | Out-Null
        }
        $rule=Get-NetFirewallRule -Name $ruleName -ErrorAction Stop
        $application=$rule | Get-NetFirewallApplicationFilter
        if($rule.Enabled.ToString() -ne 'True' -or $rule.Direction.ToString() -ne 'Outbound' -or $rule.Action.ToString() -ne 'Block' -or $application.Program -ne $program){throw 'Production outbound firewall enforcement was not verified.'}
        $inboundName="MinecraftImport-$name-TailscaleInbound"
        $existingInbound=Get-NetFirewallRule -Name $inboundName -ErrorAction SilentlyContinue
        if($existingInbound -and $existingInbound.Description -ne 'Minecraft importer AppContainer dedicated runtime Tailscale inbound'){throw 'An inbound firewall rule name belongs to another configuration.'}
        if($existingInbound){
            Set-NetFirewallRule -Name $inboundName -Enabled True -Direction Inbound -Action Allow -Profile Any -Program $program -Protocol TCP -LocalAddress '100.100.100.100' -RemoteAddress '100.64.0.0/10' -LocalPort '25572-65535' | Out-Null
        } else {
            New-NetFirewallRule -Name $inboundName -DisplayName "Minecraft import $name Tailscale inbound" -Description 'Minecraft importer AppContainer dedicated runtime Tailscale inbound' -Enabled True -Direction Inbound -Action Allow -Profile Any -Program $program -Protocol TCP -LocalAddress '100.100.100.100' -RemoteAddress '100.64.0.0/10' -LocalPort '25572-65535' | Out-Null
        }
        $inbound=Get-NetFirewallRule -Name $inboundName -ErrorAction Stop
        $inboundApplication=$inbound | Get-NetFirewallApplicationFilter
        $inboundAddress=$inbound | Get-NetFirewallAddressFilter
        $inboundPort=$inbound | Get-NetFirewallPortFilter
        if($inbound.Enabled.ToString() -ne 'True' -or $inbound.Direction.ToString() -ne 'Inbound' -or $inbound.Action.ToString() -ne 'Allow' -or $inboundApplication.Program -ne $program -or $inboundAddress.LocalAddress -ne '100.100.100.100' -or $inboundAddress.RemoteAddress -notcontains '100.64.0.0/255.192.0.0' -and $inboundAddress.RemoteAddress -notcontains '100.64.0.0/10' -or $inboundPort.Protocol -ne 'TCP' -or $inboundPort.LocalPort -ne '25572-65535'){throw 'Production Tailscale inbound firewall enforcement was not verified.'}
    }
    # The SYSTEM task executes only a protected Program Files copy. The panel
    # receives a reviewable published copy, which is never its execution source.
    $brokerSource=Join-Path $PSScriptRoot 'import-network-broker.ps1'
    if(-not(Test-Path -LiteralPath $brokerSource -PathType Leaf)){throw 'The reviewed network broker source is missing.'}
    $brokerRoot=Join-Path $env:ProgramFiles 'MinecraftImportBroker'
    if((Test-Path -LiteralPath $brokerRoot) -and ((Get-Item -LiteralPath $brokerRoot).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'The protected broker directory cannot be a reparse point.'}
    New-Item -ItemType Directory -Force -Path $brokerRoot | Out-Null
    $brokerScript=Join-Path $brokerRoot 'import-network-broker.ps1'
    Copy-Item -LiteralPath $brokerSource -Destination $brokerScript -Force
    & icacls.exe $brokerRoot /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Cannot protect the SYSTEM network broker code directory.'}
    & icacls.exe $brokerRoot /setowner '*S-1-5-18' /T /Q | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Cannot protect SYSTEM network broker ownership.'}
    Copy-Item -LiteralPath $brokerSource -Destination 'D:\MinecraftStartPanel\import-network-broker.ps1' -Force
    $taskName='MinecraftImportNetworkBroker'
    $description='Minecraft importer registered AppContainer inbound loopback broker'
    $existingTask=Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if($existingTask -and $existingTask.Description -ne $description){throw 'The network broker task name belongs to another task.'}
    $action=New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+$brokerScript+'"')
    $trigger=New-ScheduledTaskTrigger -AtStartup
    $principal=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    if($existingTask){Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue}
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $description -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    $registeredTask=Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
    if($registeredTask.Principal.UserId -notin @('SYSTEM','S-1-5-18') -or $registeredTask.Actions.Execute -ne $action.Execute -or $registeredTask.Actions.Arguments -ne $action.Arguments){throw 'The installed network broker task differs from the reviewed task.'}
    $firewallVerified=$true
}
if((Test-Path -LiteralPath $configPath) -and -not $EnableProductionFirewall){
    $previous=Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    # Never trust an old true flag without re-inspecting all actual rules.
    if($previous.production_firewall_verified){
        $firewallVerified=$true
        foreach($name in $runtimes.Keys){
            $rule=Get-NetFirewallRule -Name "MinecraftImport-$name-BlockOutbound" -ErrorAction SilentlyContinue
            if(-not $rule){$firewallVerified=$false;break}
            $application=$rule | Get-NetFirewallApplicationFilter
            if($rule.Enabled.ToString() -ne 'True' -or $rule.Action.ToString() -ne 'Block' -or $rule.Direction.ToString() -ne 'Outbound' -or $application.Program -ne $runtimes[$name]){$firewallVerified=$false;break}
            $inbound=Get-NetFirewallRule -Name "MinecraftImport-$name-TailscaleInbound" -ErrorAction SilentlyContinue
            if(-not $inbound){$firewallVerified=$false;break}
            $inboundApplication=$inbound | Get-NetFirewallApplicationFilter
            if($inbound.Enabled.ToString() -ne 'True' -or $inbound.Action.ToString() -ne 'Allow' -or $inbound.Direction.ToString() -ne 'Inbound' -or $inboundApplication.Program -ne $runtimes[$name]){$firewallVerified=$false;break}
        }
        $previousTask=Get-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -ErrorAction SilentlyContinue
        if(-not $previousTask -or $previousTask.State.ToString() -ne 'Running'){$firewallVerified=$false}
    }
}
$gatewaySupport=$null
$panelDefaults=Join-Path $PSScriptRoot 'config.json'
$entryOnly=$false
if(Test-Path -LiteralPath $panelDefaults -PathType Leaf){$entryOnly=(Get-Content -LiteralPath $panelDefaults -Raw | ConvertFrom-Json).gateway_default_enabled -eq $true}
$installedBroker=Join-Path $env:ProgramFiles 'MinecraftImportBroker\import-network-broker.ps1'
$reviewedBroker=Join-Path $PSScriptRoot 'import-network-broker.ps1'
if($firewallVerified -and $entryOnly -and (Test-Path -LiteralPath $installedBroker -PathType Leaf) -and (Test-Path -LiteralPath $reviewedBroker -PathType Leaf)){
    $activeBrokerTask=Get-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -ErrorAction SilentlyContinue
    if($activeBrokerTask -and $activeBrokerTask.State.ToString() -eq 'Running' -and
       (Get-FileHash -LiteralPath $installedBroker).Hash -eq (Get-FileHash -LiteralPath $reviewedBroker).Hash -and
       [IO.File]::ReadAllText($reviewedBroker).Contains('windows-appcontainer-gateway-v1')){
        $gatewaySupport='windows-appcontainer-gateway-v1'
        . (Join-Path $PSScriptRoot 'gateway-network-policy.ps1')
        Set-MinecraftGatewayInboundPolicy -Runtimes ([pscustomobject]$runtimes) | Out-Null
    }
}
$config=[ordered]@{backend='windows-appcontainer-v1';active_process_limit=1;test_active_process_limit=32;production_firewall_verified=$firewallVerified;gateway_backend_support=$gatewaySupport;runtimes=$runtimes;provisioned_at=(Get-Date).ToString('o')}
$config | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $configPath -Encoding utf8
$setupSuccess=$true
[ordered]@{configured=$true;backend='windows-appcontainer-v1';runtimes=@($runtimes.Keys);productionFirewallVerified=$firewallVerified;untrustedCodeExecuted=$false} | ConvertTo-Json -Depth 4
} catch {
    $setupErrorType=$_.Exception.GetType().FullName
    throw
} finally {
    $resultRoot='D:\MinecraftImportWork'
    if((Test-Path -LiteralPath $resultRoot -PathType Container) -and -not((Get-Item -LiteralPath $resultRoot).Attributes -band [IO.FileAttributes]::ReparsePoint)){
        [ordered]@{success=$setupSuccess;type=if($setupSuccess){'completed'}else{$setupErrorType};productionRequested=[bool]$EnableProductionFirewall;finishedAt=(Get-Date).ToString('o');untrustedCodeExecuted=$false} | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath (Join-Path $resultRoot 'setup-admin-result.json') -Encoding utf8
    }
}
