"""Zero-dependency Windows System Tray icon for Continuum."""

from __future__ import annotations

import subprocess
import sys


def run_windows_tray(url: str) -> None:
    """Launch a native Windows Forms NotifyIcon in a PowerShell STA process."""
    if sys.platform != "win32":
        return

    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$icon = [System.Drawing.SystemIcons]::Application
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Icon = $icon
$notify.Text = "Continuum Control Center"
$notify.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$openItem = $menu.Items.Add("Open Control Center")
$openItem.Add_Click({{ Start-Process "{url}" }})
$exitItem = $menu.Items.Add("Exit")
$exitItem.Add_Click({{
    $notify.Visible = $false
    [System.Windows.Forms.Application]::Exit()
}})
$notify.ContextMenuStrip = $menu
$notify.Add_DoubleClick({{ Start-Process "{url}" }})
[System.Windows.Forms.Application]::Run()
"""
    subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-Command", ps_script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
