#requires -Version 7.2
param(
    [Parameter(Mandatory)][string]$TailscaleAddress,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9_]{3,16}$')][string]$AdminMinecraftName,
    [string]$PanelRoot='D:\MinecraftStartPanel',
    [string]$ServerRoot='D:\MinecraftServer',
    [int]$Port=8765
)
$ErrorActionPreference='Stop'
$ip=[Net.IPAddress]::Parse($TailscaleAddress)
if($ip.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or $ip.GetAddressBytes()[0] -ne 100 -or $ip.GetAddressBytes()[1] -lt 64 -or $ip.GetAddressBytes()[1] -gt 127){throw 'Use the host Tailscale IPv4 address'}
if(Test-Path -LiteralPath (Join-Path $PanelRoot 'config.json')){throw 'Existing configuration is preserved. Choose an empty install directory.'}
$source=Join-Path $PSScriptRoot '..\panel'
$selectorJar=Join-Path $source 'gateway-selector.jar'
$selectorManifest=Join-Path $source 'gateway-selector.json'
if(-not (Test-Path -LiteralPath $selectorJar -PathType Leaf) -or -not (Test-Path -LiteralPath $selectorManifest -PathType Leaf)){
    throw 'Build the trusted selector first: python gateway-selector/build.py --java-home <JDK21>'
}
try {
    $selector=Get-Content -LiteralPath $selectorManifest -Raw | ConvertFrom-Json
    $selectorHash=(Get-FileHash -LiteralPath $selectorJar -Algorithm SHA256).Hash.ToLowerInvariant()
    if($selector.schema -ne 1 -or $selector.protocol -ne 1 -or $selector.java_major -ne 21 -or $selector.sha256 -cnotmatch '^[a-f0-9]{64}$' -or $selector.sha256 -ne $selectorHash){throw 'Invalid selector manifest or checksum'}
} catch {
    throw 'Selector validation failed. Rebuild with: python gateway-selector/build.py --java-home <JDK21>'
}
New-Item -ItemType Directory -Force -Path $PanelRoot,$ServerRoot | Out-Null
$owner=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe $PanelRoot /inheritance:r /grant:r "*${owner}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if($LASTEXITCODE -ne 0){throw 'Cannot secure panel directory'}
Get-ChildItem -LiteralPath $source -File | Copy-Item -Destination $PanelRoot
$clientSource=Join-Path $source 'client-selectors'
if(Test-Path -LiteralPath (Join-Path $clientSource 'catalog.json') -PathType Leaf){Copy-Item -LiteralPath $clientSource -Destination (Join-Path $PanelRoot 'client-selectors') -Recurse}
# Public sources use an example address; install only the supplied Tailscale IP.
$panelFile=Join-Path $PanelRoot 'panel.py'
[IO.File]::WriteAllText($panelFile,[IO.File]::ReadAllText($panelFile).Replace('100.100.100.100',$TailscaleAddress))
foreach($name in @('setup-import-worker.ps1','enable-import-auth-admin.ps1','import-auth-firewall.ps1','import-network-broker.ps1','configure-curseforge-key.ps1','install-gateway-network-support.ps1','gateway-network-policy.ps1')){
    $scriptSource=Join-Path $PSScriptRoot $name
    [IO.File]::WriteAllText((Join-Path $PanelRoot $name),[IO.File]::ReadAllText($scriptSource).Replace('100.100.100.100',$TailscaleAddress))
}
$secure=Read-Host 'Create Admin password' -AsSecureString
$pointer=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $password=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if(-not [regex]::IsMatch($password,'\A[\x21-\x7e]{8,128}\z')){throw 'Use 8-128 English letters, digits or ASCII symbols, without spaces'}
    $salt=[Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
    $hash=[Security.Cryptography.Rfc2898DeriveBytes]::Pbkdf2([Text.Encoding]::UTF8.GetBytes($password),$salt,600000,[Security.Cryptography.HashAlgorithmName]::SHA256,32)
    $saltHex=[Convert]::ToHexString($salt).ToLowerInvariant()
    $hashHex=[Convert]::ToHexString($hash).ToLowerInvariant()
    $accounts=[ordered]@{version=1;users=@([ordered]@{id=[Guid]::NewGuid().ToString('N');username='Admin';minecraft_name=$AdminMinecraftName;role='admin';algorithm='pbkdf2-sha256';iterations=600000;salt=$saltHex;password_hash=$hashHex})}
    $accounts | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $PanelRoot 'users.json') -Encoding UTF8
    $config=[ordered]@{server_root=$ServerRoot;port=$Port;subnet='100.64.0.0/10';bind_addresses=@('127.0.0.1',$TailscaleAddress);users_required=$true;device_binding_required=$true;gateway_default_enabled=$true;servers=@()}
    $config | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $PanelRoot 'config.json') -Encoding UTF8
} finally {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer);$password=$null}
$rsa=[Security.Cryptography.RSA]::Create(3072)
$request=[Security.Cryptography.X509Certificates.CertificateRequest]::new('CN=Minecraft Tailscale Start',$rsa,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
$san=[Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
$san.AddIpAddress($ip);$san.AddIpAddress([Net.IPAddress]::Loopback)
$request.CertificateExtensions.Add($san.Build())
$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($false,$false,0,$true))
$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new([Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature,$true))
$oids=[Security.Cryptography.OidCollection]::new();$oids.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.1')) | Out-Null
$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($oids,$false))
$certificate=$request.CreateSelfSigned([DateTimeOffset]::UtcNow.AddMinutes(-5),[DateTimeOffset]::UtcNow.AddYears(1))
[IO.File]::WriteAllText((Join-Path $PanelRoot 'certificate.pem'),$certificate.ExportCertificatePem())
[IO.File]::WriteAllText((Join-Path $PanelRoot 'private-key.pem'),$rsa.ExportPkcs8PrivateKeyPem())
[IO.File]::WriteAllBytes((Join-Path $PanelRoot 'public-certificate.cer'),$certificate.Export([Security.Cryptography.X509Certificates.X509ContentType]::Cert))
Write-Host 'Private configuration created. Configure the initial manual server and complete the network/import-worker setup before exposing the panel.'
