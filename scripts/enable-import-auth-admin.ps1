$ErrorActionPreference='Stop'
$success=$false
$failureType=$null
$brokerRoot=Join-Path $env:ProgramFiles 'MinecraftImportBroker'
$resultPath='D:\MinecraftImportWork\enable-auth-admin-result.json'
try {
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    if(-not([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Administrator permission is required for dedicated runtime authentication firewall rules.'}
    $rootItem=Get-Item -LiteralPath $brokerRoot -ErrorAction Stop
    if($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'The protected broker root cannot be redirected.'}
    $task=Get-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -ErrorAction Stop
    if($task.Description -ne 'Minecraft importer registered AppContainer inbound loopback broker' -or $task.Principal.UserId -notin @('SYSTEM','S-1-5-18')){throw 'The network broker task is not the reviewed SYSTEM task.'}
    $expectedScript=Join-Path $brokerRoot 'import-network-broker.ps1'
    $expectedArguments='-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "'+$expectedScript+'"'
    if($task.Actions.Count -ne 1 -or $task.Actions.Execute -ne "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -or $task.Actions.Arguments -ne $expectedArguments){throw 'Unexpected network broker task action.'}
    foreach($file in @('import-auth-firewall.ps1','import-network-broker.ps1')){
        $source=Join-Path $PSScriptRoot $file
        $destination=Join-Path $brokerRoot $file
        if(-not(Test-Path -LiteralPath $source -PathType Leaf) -or ((Get-Item -LiteralPath $source).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'The reviewed authentication policy source is missing or redirected.'}
        if((Test-Path -LiteralPath $destination) -and ((Get-Item -LiteralPath $destination).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'A protected broker code destination is redirected.'}
    }
    Stop-ScheduledTask -TaskName 'MinecraftImportNetworkBroker'
    foreach($file in @('import-auth-firewall.ps1','import-network-broker.ps1')){
        $target=Join-Path $brokerRoot $file
        if(Test-Path -LiteralPath $target){
            & "$env:SystemRoot\System32\takeown.exe" /F $target /A | Out-Null
            if($LASTEXITCODE -ne 0){throw 'Cannot maintain ownership of protected broker code'}
            & icacls.exe $target /reset /Q | Out-Null
            if($LASTEXITCODE -ne 0){throw 'Cannot restore protected broker file inheritance'}
        }
        [IO.File]::WriteAllBytes($target,[IO.File]::ReadAllBytes((Join-Path $PSScriptRoot $file)))
    }
    & icacls.exe $brokerRoot /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' /Q | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Could not protect authentication policy code ACLs.'}
    foreach($file in @('import-auth-firewall.ps1','import-network-broker.ps1')){
        $target=Join-Path $brokerRoot $file
        $acl=New-Object Security.AccessControl.FileSecurity
        $acl.SetAccessRuleProtection($true,$false)
        foreach($pair in @(@('S-1-5-18','FullControl'),@('S-1-5-32-544','FullControl'),@('S-1-5-32-545','ReadAndExecute'))){
            $principal=New-Object Security.Principal.SecurityIdentifier($pair[0])
            $rights=[Security.AccessControl.FileSystemRights]$pair[1]
            $rule=New-Object Security.AccessControl.FileSystemAccessRule($principal,$rights,[Security.AccessControl.AccessControlType]::Allow)
            $acl.AddAccessRule($rule)
        }
        $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')))
        Set-Acl -LiteralPath $target -AclObject $acl
    }
    # takeown above assigns existing files to Administrators. This is a
    # protected owner too; moving ownership to SYSTEM is unnecessary.
    foreach($file in @('import-auth-firewall.ps1','import-network-broker.ps1')){
        if((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $file) -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath (Join-Path $brokerRoot $file) -Algorithm SHA256).Hash){throw 'Deployed authentication policy code does not match reviewed source.'}
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path 'D:\MinecraftStartPanel' $file) -Force
    }
    . (Join-Path $brokerRoot 'import-auth-firewall.ps1')
    $health=Update-MinecraftAuthFirewall
    if(-not $health.ready){throw 'Official authentication firewall rules did not pass actual rule verification.'}
    $configPath='D:\MinecraftImportWork\worker-config.json'
    $config=Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if($config.backend -ne 'windows-appcontainer-v1'){throw 'Unexpected worker configuration backend.'}
    $config | Add-Member -NotePropertyName auth_network_policy -NotePropertyValue 'official-auth-https-ipv4-v1' -Force
    $config | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $configPath -Encoding UTF8
    Start-ScheduledTask -TaskName 'MinecraftImportNetworkBroker'
    Start-Sleep -Seconds 2
    $task=Get-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -ErrorAction Stop
    if($task.State.ToString() -ne 'Running'){throw 'The protected network broker did not remain running.'}
    $success=$true
} catch {
    $failureType=$_.Exception.GetType().FullName
    ($_ | Out-String) | Set-Content -LiteralPath 'D:\MinecraftImportWork\auth-admin-failure-private.log' -Encoding UTF8
    # Restarting the protected broker retries fixed-domain DNS and fails closed.
    Start-ScheduledTask -TaskName 'MinecraftImportNetworkBroker' -ErrorAction SilentlyContinue
    throw
} finally {
    [ordered]@{success=$success;type=if($success){'completed'}else{$failureType};finished_at=[DateTimeOffset]::UtcNow.ToString('o');policy='official-auth-https-ipv4-v1';noPasswords=$true} | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $resultPath -Encoding UTF8
}
