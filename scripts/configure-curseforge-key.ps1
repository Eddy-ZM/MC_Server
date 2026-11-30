$ErrorActionPreference='Stop'
$base='D:\MinecraftStartPanel'
if(-not(Test-Path -LiteralPath (Join-Path $base 'panel.py'))){throw '请在运行开服网站的 Windows 主机执行此文件。'}
$secure=Read-Host '粘贴获批的 CurseForge API 密钥（不会显示）' -AsSecureString
$pointer=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $key=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer).Trim()
    if($key.Length -lt 10 -or $key.Length -gt 4096 -or $key -match '[\r\n]'){throw '密钥格式不正确'}
    $path=Join-Path $base 'curseforge-api-key.txt'
    [IO.File]::WriteAllText($path,$key,[Text.UTF8Encoding]::new($false))
    $owner=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls.exe $path /inheritance:r /grant:r "*${owner}:F" '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null
    if($LASTEXITCODE -ne 0){throw '无法限制密钥文件权限'}
    Write-Host '密钥已仅保存在此主机。后续导入任务会读取它，不需要重启游戏。'
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    $key=$null
}
