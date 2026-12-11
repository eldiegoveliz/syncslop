<# Install a private desktop peer and app-window shortcuts on Windows 10 x64. #>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'SyncslopDesktop'),
    [string]$DataDir = (Join-Path $env:USERPROFILE 'Syncslop Desktop'),
    [string]$PythonExe,
    [string]$ShortcutRoot,
    [switch]$Autostart,
    [switch]$NoWindow
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Windows 10 x64 is required.' }
$source = Join-Path (Split-Path $PSScriptRoot) 'app'

function Private-Directory([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    $ancestor = [System.IO.DirectoryInfo]$full
    while ($ancestor) {
        if (Test-Path -LiteralPath $ancestor.FullName) {
            if ((Get-Item -LiteralPath $ancestor.FullName -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw 'Installation paths cannot contain junctions or symlinks.'
            }
        }
        $ancestor = $ancestor.Parent
    }
    [void][System.IO.Directory]::CreateDirectory($full)
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @([System.Security.Principal.WindowsIdentity]::GetCurrent().User,
                       (New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')))) {
        $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule(
            $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    }
    if ($PSVersionTable.PSVersion.Major -ge 6) {
        [System.IO.FileSystemAclExtensions]::SetAccessControl([System.IO.DirectoryInfo]$full, $acl)
    } else { [System.IO.Directory]::SetAccessControl($full, $acl) }
    return $full
}

$InstallDir = Private-Directory $InstallDir
if (-not $PythonExe) {
    if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString() -ne 'X64') {
        throw 'This desktop kit contains the x64 runtime. ARM64 and 32-bit Windows need separate packages.'
    }
    # Same official runtime and digest as the existing native peer installer.
    $version = '3.13.16'
    $expected = '97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297'
    $runtime = Join-Path $InstallDir ('runtime\python-' + $version + '-amd64')
    $PythonExe = Join-Path $runtime 'python.exe'
    if (-not (Test-Path -LiteralPath $PythonExe)) {
        $cache = Private-Directory (Join-Path $InstallDir 'cache')
        $archive = Join-Path $cache ('python-' + $version + '-embed-amd64.zip')
        $bundled = Join-Path (Split-Path $PSScriptRoot) ('runtime\python-' + $version + '-embed-amd64.zip')
        if (Test-Path -LiteralPath $bundled) { Copy-Item -LiteralPath $bundled -Destination $archive -Force }
        if (-not (Test-Path -LiteralPath $archive)) {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri ('https://www.python.org/ftp/python/' + $version + '/python-' + $version + '-embed-amd64.zip') -OutFile $archive
        }
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) {
            throw 'The private Python runtime failed its pinned SHA-256 check.'
        }
        [void](Private-Directory $runtime)
        Expand-Archive -LiteralPath $archive -DestinationPath $runtime -Force
    }
}
$PythonExe = (Get-Item -LiteralPath $PythonExe).FullName
$bootstrap = 'import sys; sys.path.insert(0,sys.argv[1]); import peer_desktop; raise SystemExit(peer_desktop.main(sys.argv[2:]))'
$arguments = @('-B', '-c', $bootstrap, $source, '--install-dir', $InstallDir, 'install', '--source', $source, '--data-dir', $DataDir, '--no-window')
& $PythonExe @arguments
if ($LASTEXITCODE -ne 0) { throw 'Desktop installation failed; state/runtime.log retains startup details.' }

$webview = Private-Directory (Join-Path $InstallDir 'webview')
foreach ($file in 'window.ps1','Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll','WebView2Loader.dll','LICENSE.txt') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "webview\$file") -Destination $webview -Force
}
$icon = Join-Path $InstallDir 'syncslop.ico'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'syncslop.ico') -Destination $icon -Force
$shell = New-Object -ComObject WScript.Shell
try {
    $pythonw = Join-Path (Split-Path $PythonExe) 'pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $PythonExe }
    $launcher = Join-Path $InstallDir 'peer_desktop.py'
    $menu = if ($ShortcutRoot) { Join-Path $ShortcutRoot 'Start Menu' } else { [Environment]::GetFolderPath('Programs') }
    $desktop = if ($ShortcutRoot) { Join-Path $ShortcutRoot 'Desktop' } else { [Environment]::GetFolderPath('Desktop') }
    $targets = @(@{ Folder=$menu; Action='open'; Name='Syncslop' },
                 @{ Folder=$menu; Action='stop'; Name='Stop Syncslop' },
                 @{ Folder=$desktop; Action='open'; Name='Syncslop' })
    if ($Autostart) {
        $startup = if ($ShortcutRoot) { Join-Path $ShortcutRoot 'Startup' } else { [Environment]::GetFolderPath('Startup') }
        $targets += @{ Folder=$startup; Action='start'; Name='Syncslop Desktop' }
    }
    foreach ($target in $targets) {
        [void][System.IO.Directory]::CreateDirectory($target.Folder)
        $link = $shell.CreateShortcut((Join-Path $target.Folder ($target.Name + '.lnk')))
        $link.TargetPath = $pythonw
        $link.Arguments = '"' + $launcher + '" --install-dir "' + $InstallDir + '" ' + $target.Action
        $link.WorkingDirectory = $InstallDir
        $link.IconLocation = $icon + ',0'
        $link.Description = 'Syncslop desktop'
        $link.Save()
    }
} finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
if (-not $NoWindow) {
    & $PythonExe '-B' '-c' $bootstrap $InstallDir '--install-dir' $InstallDir 'open'
    if ($LASTEXITCODE -ne 0) { throw 'Syncslop is installed, but its desktop window could not open.' }
}
Write-Output 'Syncslop is ready. Use the Syncslop shortcut to reopen it.'
