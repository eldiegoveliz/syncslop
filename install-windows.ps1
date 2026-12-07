<#
.SYNOPSIS
Installs Syncslop as a native per-user Windows application, without UAC.
.DESCRIPTION
Run from the extracted public release bundle. Select the folder to sync and
separate Syncslop bridge/trash storage. Credentials stay in LocalAppData.
An existing compatible Python may be supplied; otherwise a SHA-256-pinned
official CPython embedded runtime is installed privately. No pip dependencies.
The desktop and login shortcuts use a stable launcher with activation rollback.
#>
[CmdletBinding()]
param(
    [string]$SourceDir = $PSScriptRoot,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Syncslop'),
    [string]$CollectionRoot,
    [ValidateSet("Sync", "ReceiveVault", "SendDirect")]
    [string]$SetupMode,
    [string]$SyncslopRoot,
    [string]$PythonExe,
    [string]$EmbeddedArchive,
    [string]$ShortcutRoot,
    [switch]$NonInteractive,
    [switch]$NoStartup,
    [switch]$NoDesktopShortcut
)
$ErrorActionPreference = 'Stop'
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
if ($env:OS -ne 'Windows_NT') { throw 'This installer requires native Windows.' }

$inheritedModulePath = $env:PSModulePath
try {
    # Python/cmd children of pwsh inherit PS7 module paths even when they launch
    # Windows PowerShell 5. Use this host's inbox modules for the whole setup,
    # then restore the caller's environment when invoked from an open shell.
    $env:PSModulePath = Join-Path $PSHOME 'Modules'

function Set-PrivateDirectory([string]$Path) {
    $ancestor = [System.IO.DirectoryInfo]([System.IO.Path]::GetFullPath($Path))
    while ($ancestor) {
        if (Test-Path -LiteralPath $ancestor.FullName) {
            $item = Get-Item -LiteralPath $ancestor.FullName -Force
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw 'Private installation storage cannot contain a junction or symlink.'
            }
        }
        $ancestor = $ancestor.Parent
    }
    [void][System.IO.Directory]::CreateDirectory($Path)
    $security = New-Object System.Security.AccessControl.DirectorySecurity
    $security.SetAccessRuleProtection($true, $false)
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $systemSid = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')
    foreach ($identity in @($sid, $systemSid)) {
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $identity, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $security.AddAccessRule($rule)
    }
    # Use the host runtime directly: Windows PowerShell 5 can otherwise load
    # the incompatible Security module inherited from a parent pwsh 7 process.
    if ($PSVersionTable.PSVersion.Major -ge 6) {
        [System.IO.FileSystemAclExtensions]::SetAccessControl([System.IO.DirectoryInfo]$Path, $security)
    } else {
        [System.IO.Directory]::SetAccessControl($Path, $security)
    }
    return (Get-Item -LiteralPath $Path).FullName
}

function Select-Folder([string]$Description) {
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = $Description
    $dialog.ShowNewFolderButton = $true
    try {
        if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
            throw 'Installation canceled before configuration changed.'
        }
        return $dialog.SelectedPath
    } finally { $dialog.Dispose() }
}

function Select-SetupMode {
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.Form
    $dialog.Text = 'Syncslop setup - 1 of 3: Choose how to use this laptop'
    $dialog.StartPosition = 'CenterScreen'
    $dialog.FormBorderStyle = 'FixedDialog'
    $dialog.MaximizeBox = $false
    $dialog.MinimizeBox = $false
    $dialog.AutoSize = $true
    $dialog.AutoSizeMode = 'GrowAndShrink'
    $choices = New-Object System.Windows.Forms.FlowLayoutPanel
    $choices.AutoSize = $true
    $choices.FlowDirection = 'TopDown'
    $choices.WrapContents = $false
    $choices.Padding = New-Object System.Windows.Forms.Padding(16)
    $dialog.Controls.Add($choices)
    $intro = New-Object System.Windows.Forms.Label
    $intro.Text = "What should this laptop do?`r`nYou will choose storage next. Pair your other device after installation."
    $intro.AutoSize = $true
    $intro.MaximumSize = New-Object System.Drawing.Size(560, 0)
    $intro.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 16)
    $choices.Controls.Add($intro)
    foreach ($role in @(
        @{ Id = 'ReceiveVault'; Label = "Keep backups from my phone on this laptop`r`nChoose this for phone-to-laptop backup. No laptop folder is sent." },
        @{ Id = 'SendDirect'; Label = "Back up a folder from this laptop`r`nChoose a laptop folder to send to another device as a backup." },
        @{ Id = 'Sync'; Label = "Keep a folder the same on both devices`r`nChanges and deletions can travel in both directions." }
    )) {
        $button = New-Object System.Windows.Forms.Button
        $button.Text = $role.Label
        $button.Tag = $role.Id
        $button.Size = New-Object System.Drawing.Size(560, 76)
        $button.TextAlign = 'MiddleLeft'
        $button.Padding = New-Object System.Windows.Forms.Padding(12, 0, 12, 0)
        $button.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 8)
        $button.Add_Click({
            param($sender, $eventArgs)
            $window = $sender.FindForm()
            $window.Tag = $sender.Tag
            $window.DialogResult = [System.Windows.Forms.DialogResult]::OK
        })
        $choices.Controls.Add($button)
    }
    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Text = 'Cancel setup'
    $cancel.AutoSize = $true
    $cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $choices.Controls.Add($cancel)
    $dialog.CancelButton = $cancel
    try {
        if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
            throw 'Installation canceled before configuration changed.'
        }
        return $dialog.Tag
    } finally { $dialog.Dispose() }
}

function Invoke-Python([string[]]$Arguments) {
    & $script:PythonExe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Syncslop setup command failed ($LASTEXITCODE)." }
}

function Add-Shortcut([string]$Folder, [string]$Name) {
    [void][System.IO.Directory]::CreateDirectory($Folder)
    $shell = New-Object -ComObject WScript.Shell
    try {
        $shortcut = $shell.CreateShortcut((Join-Path $Folder ($Name + '.lnk')))
        $windowless = Join-Path (Split-Path $script:PythonExe) 'pythonw.exe'
        $shortcut.TargetPath = $(if (Test-Path -LiteralPath $windowless) { $windowless } else { $script:PythonExe })
        $launcher = Join-Path $script:InstallDir 'peer_windows_launcher.py'
        # Windows filenames cannot contain quotes. Spaces remain quoted; no cmd
        # shell is involved in the shortcut argument parsing.
        $shortcut.Arguments = '"' + $launcher + '" --install-dir "' + $script:InstallDir + '" start'
        $shortcut.WorkingDirectory = $script:InstallDir
        $shortcut.Description = 'Open Syncslop and its offline dashboard'
        $shortcut.WindowStyle = 7
        $shortcut.Save()
    } finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
}

$SourceDir = (Get-Item -LiteralPath $SourceDir).FullName
$InstallDir = Set-PrivateDirectory ([System.IO.Path]::GetFullPath($InstallDir))
$state = Set-PrivateDirectory (Join-Path $InstallDir 'state')
$secrets = Set-PrivateDirectory (Join-Path $InstallDir 'secrets')
$cache = Set-PrivateDirectory (Join-Path $InstallDir 'cache')
$config = Join-Path $state 'config.json'
$existingInstall = Test-Path -LiteralPath $config

# Preserve configured collections/pairing on rerun. Dialogs are only first-use.
if (-not $existingInstall) {
    if (-not $SetupMode) {
        $SetupMode = if ($NonInteractive -or $CollectionRoot) { 'Sync' } else { Select-SetupMode }
    }
    if ($SetupMode -eq 'ReceiveVault' -and $CollectionRoot) {
        throw 'ReceiveVault needs a vault storage location only. Omit -CollectionRoot.'
    }
    if (-not $SyncslopRoot) {
        if ($NonInteractive) { throw '-SyncslopRoot is required for an unattended first install.' }
        $prompt = if ($SetupMode -eq 'ReceiveVault') { 'Step 2 of 3: Choose where to keep phone backups. Pick a drive with room for them.' }
                  else { 'Step 2 of 3: Choose Syncslop storage for transfer data and trash, separate from an existing source folder.' }
        $SyncslopRoot = Select-Folder $prompt
    }
    if ($SetupMode -eq 'SendDirect' -and -not $CollectionRoot) {
        if ($NonInteractive) { throw 'SendDirect requires -CollectionRoot for an unattended install.' }
        $CollectionRoot = Select-Folder 'Step 2 of 3: Choose the laptop folder to back up to the other device'
    }
    if ($SetupMode -eq 'Sync' -and -not $CollectionRoot) {
        $CollectionRoot = Join-Path $SyncslopRoot 'files'
        if (-not $NonInteractive) {
            Add-Type -AssemblyName System.Windows.Forms
            $answer = [System.Windows.Forms.MessageBox]::Show(
                "Choose Yes to synchronize an existing folder.`r`nChoose No to use a new files folder inside the storage location you selected.`r`nChanges and deletions can travel in both directions after pairing.",
                'Choose synchronized files', [System.Windows.Forms.MessageBoxButtons]::YesNo)
            if ($answer -eq [System.Windows.Forms.DialogResult]::Yes) {
                $CollectionRoot = Select-Folder 'Choose the existing folder to synchronize'
            }
        }
    }
    if (-not $NonInteractive) {
        $role = switch ($SetupMode) {
            'ReceiveVault' { 'Keep phone backups on this laptop' }
            'SendDirect' { 'Back up a laptop folder to another device' }
            'Sync' { 'Synchronize a folder in both directions' }
        }
        $summary = "Use: $role`r`n`r`nStorage: $SyncslopRoot"
        if ($CollectionRoot) { $summary += "`r`nSource folder: $CollectionRoot" }
        if ($SetupMode -eq 'ReceiveVault') { $summary += "`r`nNo laptop source folder will be shared." }
        $summary += "`r`n`r`nApp: $InstallDir"
        $summary += $(if ($NoStartup) { "`r`nStart at login: No" } else { "`r`nStart at login: Yes" })
        $summary += "`r`n`r`nChoose OK to install. Next, open Syncslop to connect and pair your other device."
        Add-Type -AssemblyName System.Windows.Forms
        $answer = [System.Windows.Forms.MessageBox]::Show($summary, 'Syncslop setup - 3 of 3: Review',
            [System.Windows.Forms.MessageBoxButtons]::OKCancel, [System.Windows.Forms.MessageBoxIcon]::Information)
        if ($answer -ne [System.Windows.Forms.DialogResult]::OK) {
            throw 'Installation canceled before configuration changed.'
        }
    }
    if ($CollectionRoot) {
        [void][System.IO.Directory]::CreateDirectory($CollectionRoot)
        $CollectionRoot = (Get-Item -LiteralPath $CollectionRoot).FullName
    }
    [void][System.IO.Directory]::CreateDirectory($SyncslopRoot)
    $SyncslopRoot = (Get-Item -LiteralPath $SyncslopRoot).FullName
}
Write-Host $(if ($existingInstall) { 'Updating Syncslop. Your folders, pairing, and settings will be kept.' }
            else { 'Installing Syncslop. Preparing its private runtime and checking the app...' })

if (-not $PythonExe) {
    # Fixed architecture/version hashes from the official release page:
    # https://www.python.org/downloads/release/python-31316/
    $version = '3.13.16'
    $architecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    if ($architecture -eq 'Arm64') {
        $suffix = 'arm64'
        $sha256 = '790d097697a2020477549a6764d89d22194c88d6e42caebcb2db63791e004c94'
    } elseif ($architecture -eq 'X64') {
        $suffix = 'amd64'
        $sha256 = '97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297'
    } else { throw 'The embedded runtime requires 64-bit Windows (x64 or ARM64).' }
    $runtime = Join-Path $InstallDir ('runtime\python-' + $version + '-' + $suffix)
    $PythonExe = Join-Path $runtime 'python.exe'
    if (-not (Test-Path -LiteralPath $PythonExe)) {
        $archive = Join-Path $cache ('python-' + $version + '-embed-' + $suffix + '.zip')
        if ($EmbeddedArchive) {
            if ((Get-FileHash -LiteralPath $EmbeddedArchive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $sha256) {
                throw 'The supplied embedded Python archive failed its pinned SHA-256 check.'
            }
            if ([System.IO.Path]::GetFullPath($EmbeddedArchive) -ne [System.IO.Path]::GetFullPath($archive)) {
                Copy-Item -LiteralPath $EmbeddedArchive -Destination $archive -Force
            }
        }
        $url = 'https://www.python.org/ftp/python/' + $version + '/python-' + $version + '-embed-' + $suffix + '.zip'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        if (-not (Test-Path -LiteralPath $archive)) { Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing }
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $sha256) {
            throw 'The embedded Python archive failed its pinned SHA-256 check.'
        }
        [void](Set-PrivateDirectory $runtime)
        Expand-Archive -LiteralPath $archive -DestinationPath $runtime -Force
    }
}
$PythonExe = (Get-Item -LiteralPath $PythonExe).FullName
$script:PythonExe = $PythonExe
$script:InstallDir = $InstallDir
Invoke-Python -Arguments @('-c', "import sys,sqlite3,ssl,ctypes; assert sys.version_info[:2] in ((3,11),(3,13)); assert sys.platform == 'win32'; sqlite3.connect(':memory:').execute('select 1')")

$adopted = Test-Path -LiteralPath (Join-Path $InstallDir 'peer-updates.json')
if ($adopted -and -not (Test-Path -LiteralPath (Join-Path $SourceDir 'peer_release_key.json'))) {
    throw 'This signed installation requires its original signed bootstrap kit. Updates are installed from the dashboard.'
}
foreach ($name in @('peer_platform.py', 'peer_windows_launcher.py', 'peer_windows_vendor.py')) {
    $sourceFile = Join-Path $SourceDir $name
    if (-not (Test-Path -LiteralPath $sourceFile) -and $name -ne 'peer_platform.py') {
        $sourceFile = Join-Path (Join-Path $SourceDir 'desktop') $name
    }
    if (-not (Test-Path -LiteralPath $sourceFile)) { throw "Missing public release file: $name" }
    if ($adopted) {
        $existing = Join-Path $InstallDir $name
        if (-not (Test-Path -LiteralPath $existing) -or
            (Get-FileHash -LiteralPath $existing -Algorithm SHA256).Hash -ne
            (Get-FileHash -LiteralPath $sourceFile -Algorithm SHA256).Hash) {
            throw 'The signed installation has a different stable runtime. Its active application was preserved; use dashboard updates.'
        }
        continue
    }
    # The stable bootstrap is outside immutable app versions. This replacement
    # does not stop or alter the existing worker until source staging succeeds.
    $staged = Join-Path $InstallDir ($name + '.' + [Guid]::NewGuid().ToString('N') + '.new')
    Copy-Item -LiteralPath $sourceFile -Destination $staged -Force
    $file = [System.IO.File]::Open($staged, 'Open', 'ReadWrite', 'None')
    try { $file.Flush($true) } finally { $file.Dispose() }
    $target = Join-Path $InstallDir $name
    if (Test-Path -LiteralPath $target) {
        # Windows PowerShell converts $null to an empty string for a string
        # parameter. File.Replace needs a real null when no backup is wanted.
        [System.IO.File]::Replace($staged, $target, [System.Management.Automation.Language.NullString]::Value)
    }
    else { [System.IO.File]::Move($staged, $target) }
}
$launcher = Join-Path $InstallDir 'peer_windows_launcher.py'

if (-not (Test-Path -LiteralPath $config)) {
    $configValue = @{
        version = 1; private_dir = $state; secrets_dir = $secrets; syncslop_root = $SyncslopRoot
        collections = @()
        peers = @(); mode = 'device'; open_browser = (-not $NonInteractive)
    }
    if ($SetupMode -ne 'ReceiveVault') {
        $folder = @{id = 'files'; root = $CollectionRoot; excludes = @()}
        if ($SetupMode -eq 'SendDirect') {
            $configValue.version = 2
            $folder.mode = 'vault'
            $folder.sender_bridge = $false
        }
        $configValue.collections = @($folder)
    }
    $configJson = $configValue | ConvertTo-Json -Depth 10 -Compress
    # Use explicit UTF-8 private files across the PowerShell/native boundary.
    # Console pipeline encoding varies between PowerShell hosts and code pages.
    # Each invocation owns its temporary files even if two installers overlap.
    $configurationStage = Set-PrivateDirectory (Join-Path $cache ('configure-' + [Guid]::NewGuid().ToString('N')))
    $bootstrap = Join-Path $configurationStage 'configure.py'
    $configurationInput = Join-Path $configurationStage 'input.json'
    try {
        [System.IO.File]::WriteAllText($configurationInput, $configJson, (New-Object System.Text.UTF8Encoding($false)))
    @'
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from peer_platform import validate_root,durable_write_json
with open(sys.argv[3],encoding='utf-8') as stream:
    value=json.load(stream)
private=validate_root(value['private_dir'])
data=validate_root(value['syncslop_root'])
collections=[validate_root(folder['root']) for folder in value['collections']]
for other in [data,*collections]:
    if private == other or private in other.parents or other in private.parents:
        raise ValueError('Private state must be outside synchronized and Syncslop storage')
for collection in collections:
    if data == collection or collection in data.parents:
        raise ValueError('The synchronized folder cannot contain Syncslop storage')
    if data in collection.parents and collection != data/'files':
        raise ValueError('Only the files child is a synchronized folder inside Syncslop storage')
durable_write_json(sys.argv[2],value)
'@ | Set-Content -LiteralPath $bootstrap -Encoding UTF8
        & $PythonExe $bootstrap $InstallDir $config $configurationInput
        if ($LASTEXITCODE -ne 0) { throw 'Selected folders could not be safely configured.' }
    } finally {
        Remove-Item -LiteralPath $configurationStage -Recurse -Force
    }
}

# No source tree, queue, or credentials from another installation are imported.
if (-not $adopted) {
    Invoke-Python -Arguments @($launcher, '--install-dir', $InstallDir, 'install', '--source', $SourceDir,
        '--python', $PythonExe, '--config', $config)
}
if (Test-Path -LiteralPath (Join-Path $SourceDir 'peer_release_key.json')) {
    # The extracted initial source is reviewed installation input. Keep its
    # release authority pinned privately; later updates cannot replace the pin.
    $adopt = @'
import json,sys
from pathlib import Path
root=Path(sys.argv[1]); sys.path.insert(0,str(root))
import peer_windows_launcher as native
manifest=native._read_manifest(root)
if not (root/'peer_installer.py').exists():
    sys.path.insert(0,manifest['app'])
import peer_installer
source=Path(sys.argv[3])
releases=[]
for path in source.glob('*.json'):
    value=json.loads(path.read_bytes())
    if isinstance(value,dict) and isinstance(value.get('release'),dict) and value['release'].get('package')=='syncslop-peer':
        releases.append((path,value['release']))
if len(releases)>1:
    raise ValueError('Choose one signed engine in the initial Windows kit')
inputs={}
if releases and not (root/'peer-updates.json').exists():
    metadata,release=releases[0]
    inputs={'bundle_path':source/release['bundle_name'],'metadata_path':metadata}
peer_installer.adopt_windows(root,Path(sys.argv[2]),reviewed_source=True,**inputs)
peer_installer._windows_manifest(root)
'@
    Invoke-Python -Arguments @('-c', $adopt, $InstallDir, (Join-Path $SourceDir 'peer_release_key.json'), $SourceDir)
    Invoke-Python -Arguments @($launcher, '--install-dir', $InstallDir, 'stop')
    Invoke-Python -Arguments @($launcher, '--install-dir', $InstallDir, 'start')
}
if (-not $NoStartup) {
    $startupFolder = $(if ($ShortcutRoot) { Join-Path $ShortcutRoot 'Startup' } else { [Environment]::GetFolderPath('Startup') })
    Add-Shortcut $startupFolder 'Syncslop'
}
if (-not $NoDesktopShortcut) {
    $desktopFolder = $(if ($ShortcutRoot) { Join-Path $ShortcutRoot 'Desktop' } else { [Environment]::GetFolderPath('Desktop') })
    Add-Shortcut $desktopFolder 'Syncslop'
}
Write-Output 'Syncslop is installed and running. Open the Syncslop shortcut to connect and pair your devices.'
if (-not $NonInteractive) {
    Add-Type -AssemblyName System.Windows.Forms
    $message = if ($existingInstall) { 'Syncslop is running. Your folders, paired devices, and settings were kept.' }
               else { 'Syncslop is running. Open it, choose your connection, then pair your other device. No files transfer until devices are paired.' }
    if (-not $NoDesktopShortcut) { $message += "`r`n`r`nUse the Syncslop shortcut on your desktop to open the app." }
    [void][System.Windows.Forms.MessageBox]::Show($message, 'Syncslop setup complete',
        [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Information)
}
} finally {
    $env:PSModulePath = $inheritedModulePath
}
