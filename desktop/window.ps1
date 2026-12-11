# The local ticket arrives once through a private pipe, never in process arguments.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
try {
    $url = [Uri][Console]::ReadLine()
    if ($url.Scheme -ne 'http' -or $url.Host -ne '127.0.0.1' -or $url.UserInfo) { throw 'Invalid local app address' }
    $env:PATH = $PSScriptRoot + ';' + $env:PATH
    foreach ($assembly in 'Core','WinForms') {
        [void][Reflection.Assembly]::LoadFrom((Join-Path $PSScriptRoot "Microsoft.Web.WebView2.$assembly.dll"))
    }
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'Syncslop'
    $form.Width = 1080
    $form.Height = 780
    $view = New-Object Microsoft.Web.WebView2.WinForms.WebView2
    $view.Dock = 'Fill'
    $view.CreationProperties = New-Object Microsoft.Web.WebView2.WinForms.CoreWebView2CreationProperties
    $view.CreationProperties.UserDataFolder = Join-Path (Split-Path $PSScriptRoot) 'web-profile'
    $form.Controls.Add($view)
    $view.add_CoreWebView2InitializationCompleted({
        param($sender, $eventArgs)
        if (!$eventArgs.IsSuccess) {
            [void][Windows.Forms.MessageBox]::Show('Install the WebView2 Runtime and reopen Syncslop.', 'Syncslop')
            $form.Close()
            return
        }
        $core = $sender.CoreWebView2
        $core.Settings.AreDefaultContextMenusEnabled = $false
        $core.Settings.AreDevToolsEnabled = $false
        $core.add_NavigationStarting({param($s,$e) if (([Uri]$e.Uri).GetLeftPart('Authority') -ne $url.GetLeftPart('Authority')) { $e.Cancel = $true }})
        $core.add_NewWindowRequested({param($s,$e) $e.Handled = $true})
        $core.add_DownloadStarting({param($s,$e) $e.Cancel = $true})
        $core.Navigate($url.AbsoluteUri)
    })
    $form.add_Shown({[void]$view.EnsureCoreWebView2Async($null)})
    [Windows.Forms.Application]::Run($form)
    $view.Dispose()
} catch {
    [void][Windows.Forms.MessageBox]::Show('Cannot open Syncslop. Repair the desktop app and WebView2 Runtime.', 'Syncslop')
    exit 1
}
