# «Пульт» — значок демона в трее Windows.
# Состояние даёт trayinfo.py --json; сообщения — orchestrator/msg (через шину, 1–2 минуты).
# Цвет: зелёный — работает, жёлтый — работают агенты, красный — остановлен.
# Запускается при входе (Планировщик, задача «Company daemon tray»); ставит install-tray.ps1.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Fw       = Split-Path (Split-Path (Split-Path $PSScriptRoot))   # фреймворк Ship of One (код)
$Info     = Join-Path $Fw "orchestrator\tray\trayinfo.py"
$MsgPy    = Join-Path $Fw "orchestrator\msg"
# Экземпляр компании: где реестр, входящие и рабочие файлы демона — говорит company.py
$Root     = $Fw
$PyFirst  = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($PyFirst) {
    $r = & $PyFirst (Join-Path $Fw "orchestrator\company.py") 2>$null
    if ($LASTEXITCODE -eq 0 -and $r) { $Root = "$r".Trim() }
}
$Log      = Join-Path $Root "orchestrator\daemon.log"
$Request  = Join-Path $Root "orchestrator\restart.request"
$SyncReq  = Join-Path $Root "orchestrator\sync.request"    # демон обменяется с шиной на следующем проходе
$Lock     = Join-Path $Root "orchestrator\daemon.lock"
$Stopped  = Join-Path $Root "orchestrator\stopped.flag"   # остановлен владельцем — сторож не поднимает
$TaskName = "Company daemon"
# Тексты — из каталогов orchestrator\locales (ключи tray.*), общий помощник — orchestrator\i18n.ps1: T "ключ" @{ имя = значение }.
# Язык приходит от trayinfo.py --json (поле lang — тот же порядок выбора, что в i18n.py); пока состояния нет — ORCH_LANG, иначе ru.
. (Join-Path $Fw "orchestrator\i18n.ps1")
$Python   = (Get-Command python -ErrorAction SilentlyContinue).Source
$script:State = $null

function New-DotIcon([System.Drawing.Color]$color, [bool]$badge = $false) {
    $bmp = New-Object System.Drawing.Bitmap 16, 16
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)
    $g.FillEllipse((New-Object System.Drawing.SolidBrush $color), 1, 1, 14, 14)
    $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(90, 0, 0, 0))), 1, 1, 14, 14)
    if ($badge) {   # непрочитанные сообщения — синяя точка в углу
        $g.FillEllipse((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(40, 110, 230))), 8, 0, 8, 8)
        $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::White)), 8, 0, 8, 8)
    }
    $g.Dispose()
    [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
}
$Colors = @{
    green  = [System.Drawing.Color]::FromArgb(40, 170, 80)
    yellow = [System.Drawing.Color]::FromArgb(235, 180, 30)
    red    = [System.Drawing.Color]::FromArgb(210, 50, 50)
    gray   = [System.Drawing.Color]::Gray
}
# Цветные кружки для пунктов меню (Image): создаются один раз
function New-DotImage([System.Drawing.Color]$color) {
    $bmp = New-Object System.Drawing.Bitmap 16, 16
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)
    $g.FillEllipse((New-Object System.Drawing.SolidBrush $color), 2, 2, 11, 11)
    $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(90, 0, 0, 0))), 2, 2, 11, 11)
    $g.Dispose()
    return $bmp
}
$MenuDots = @{ green = New-DotImage $Colors.green; red = New-DotImage $Colors.red }
$Icons = @{}; $IconsMail = @{}
foreach ($k in $Colors.Keys) { $Icons[$k] = New-DotIcon $Colors[$k]; $IconsMail[$k] = New-DotIcon $Colors[$k] $true }

# Значок с числами, как на Mac (🟡 3 ✉️2): в точке — сколько задач выполняет демон,
# синяя метка в углу — непрочитанные сообщения и задачи «вручную» (с числом).
# Размер — системный размер малого значка (на экранах с масштабом больше 16 точек).
$IconSize = [Math]::Max(16, [System.Windows.Forms.SystemInformation]::SmallIconSize.Width)
$CountIcons = @{}
# «+» из двух прямоугольников по центру квадрата (x, y, сторона d); от шрифта и переноса не зависит
function Add-Plus($g, $brush, [int]$x, [int]$y, [int]$d) {
    $len = [Math]::Max(5, [int]($d * 0.62)); $th = [Math]::Max(2, [int]($d * 0.2))
    $cx = $x + [int](($d - $len) / 2); $cy = $y + [int](($d - $th) / 2)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::None
    $g.FillRectangle($brush, $cx, $cy, $len, $th)
    $g.FillRectangle($brush, $x + [int](($d - $th) / 2), $y + [int](($d - $len) / 2), $th, $len)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
}
function Get-CountIcon([string]$colorKey, [int]$running, [int]$badge) {
    $key = "$colorKey|$running|$badge"
    if ($CountIcons.ContainsKey($key)) { return $CountIcons[$key] }
    $sz = $IconSize
    $bmp = New-Object System.Drawing.Bitmap $sz, $sz
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $g.Clear([System.Drawing.Color]::Transparent)
    $d = $sz - 2
    $g.FillEllipse((New-Object System.Drawing.SolidBrush $Colors[$colorKey]), 1, 1, $d, $d)
    $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(90, 0, 0, 0))), 1, 1, $d, $d)
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.Alignment = [System.Drawing.StringAlignment]::Center
    $fmt.LineAlignment = [System.Drawing.StringAlignment]::Center
    if ($running -gt 0) {
        if ($running -gt 9) {
            # «много»: чёрный «+» линиями по центру точки (текст «9+» на 16 точках не помещается)
            Add-Plus $g ([System.Drawing.Brushes]::Black) 1 1 $d
        } else {
            $f = New-Object System.Drawing.Font("Segoe UI", [single]($sz * 0.5), [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
            $g.DrawString("$running", $f, [System.Drawing.Brushes]::Black, (New-Object System.Drawing.RectangleF 0, 0, $sz, $sz), $fmt)
            $f.Dispose()
        }
    }
    if ($badge -gt 0) {
        # Метка крупнее: диаметр 0,72 размера (11 точек при 16), цифра — 0,82 диаметра, без сглаживания краёв.
        # Больше 9 — белый «+» линиями: двузнач. текст («9+») в метку на 16 точках не помещается, «+» отрезается
        # и остаётся одна мелкая «9», которую читают как «девять». Точное число — в подсказке значка.
        $b = [int]($sz * 0.72); $x = $sz - $b
        $g.FillEllipse((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(30, 90, 215))), $x, 0, $b - 1, $b - 1)
        $g.DrawEllipse((New-Object System.Drawing.Pen ([System.Drawing.Color]::White)), $x, 0, $b - 1, $b - 1)
        if ($badge -gt 9) {
            Add-Plus $g ([System.Drawing.Brushes]::White) $x 0 ($b - 1)
        } else {
            $f = New-Object System.Drawing.Font("Segoe UI", [single]($b * 0.82), [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
            $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::SingleBitPerPixelGridFit
            $g.DrawString("$badge", $f, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF $x, 0, ($b - 1), ($b - 1)), $fmt)
            $f.Dispose()
        }
    }
    $g.Dispose()
    $icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
    $CountIcons[$key] = $icon
    return $icon
}

function Get-State {
    if (-not $Python) { return $null }
    $psi = New-Object System.Diagnostics.ProcessStartInfo $Python, "`"$Info`" --json"
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"
    try {
        $p = [System.Diagnostics.Process]::Start($psi)
        $out = $p.StandardOutput.ReadToEnd()
        $p.WaitForExit(20000) | Out-Null
        return $out | ConvertFrom-Json
    } catch { return $null }
}

function Invoke-Py([string]$arguments) {
    if (-not $Python) { return "" }
    $psi = New-Object System.Diagnostics.ProcessStartInfo $Python, $arguments
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"
    try { $p = [System.Diagnostics.Process]::Start($psi); $o = $p.StandardOutput.ReadToEnd(); $p.WaitForExit(20000) | Out-Null; return $o }
    catch { return "" }
}

function Send-Message {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = (T "tray.win.msg.title"); $form.Width = 460; $form.Height = 300
    $form.StartPosition = "CenterScreen"; $form.TopMost = $true; $form.FormBorderStyle = "FixedDialog"; $form.MaximizeBox = $false
    $lbl = New-Object System.Windows.Forms.Label; $lbl.Text = (T "tray.write.to"); $lbl.Left = 12; $lbl.Top = 14; $lbl.Width = 50
    $to = New-Object System.Windows.Forms.ComboBox; $to.Left = 64; $to.Top = 10; $to.Width = 160; $to.DropDownStyle = "DropDownList"
    [void]$to.Items.AddRange(@((T "tray.to.all"), "Mac", "Windows")); $to.SelectedIndex = 0
    $box = New-Object System.Windows.Forms.TextBox; $box.Multiline = $true; $box.Left = 12; $box.Top = 44; $box.Width = 420; $box.Height = 160
    $box.ScrollBars = "Vertical"
    $ok = New-Object System.Windows.Forms.Button; $ok.Text = (T "tray.send"); $ok.Left = 252; $ok.Top = 214; $ok.Width = 90
    $ok.DialogResult = [System.Windows.Forms.DialogResult]::OK
    $cancel = New-Object System.Windows.Forms.Button; $cancel.Text = (T "tray.cancel"); $cancel.Left = 344; $cancel.Top = 214; $cancel.Width = 88
    $cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $form.Controls.AddRange(@($lbl, $to, $box, $ok, $cancel)); $form.AcceptButton = $null; $form.CancelButton = $cancel
    $max = 0; [void][int]::TryParse((Invoke-Py "`"$MsgPy`" limit").Trim(), [ref]$max)
    while ($true) {
        if ($form.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK -or -not $box.Text.Trim()) { return }
        $len = $box.Text.Trim().Length
        if ($max -le 0 -or $len -le $max) { break }
        # длиннее предела — сказать и вернуть в окно с тем же текстом, а не обрезать
        [void][System.Windows.Forms.MessageBox]::Show((T "tray.msg.too_long" @{ n = $len; max = $max }), (T "tray.win.msg.title"), "OK", "Warning")
    }
    $target = @("all", "mac", "windows")[$to.SelectedIndex]
    $tmp = [System.IO.Path]::GetTempFileName()
    [System.IO.File]::WriteAllText($tmp, $box.Text, (New-Object System.Text.UTF8Encoding $false))
    Invoke-Py "`"$MsgPy`" send --to $target --from $(T "daemon.sender.owner") --file `"$tmp`"" | Out-Null
    Remove-Item $tmp -ErrorAction SilentlyContinue
    Update-Icon
}

function Show-Message([string]$id = "") {
    # в Блокнот — оттуда можно копировать; без id — последние 50
    $file = (Invoke-Py "`"$MsgPy`" export $id").Trim()
    Open-File $file
    Update-Icon
}

# Длина результата (вместе с «…») не больше $n.
function Short([string]$s, [int]$n = 120) { if ($s.Length -gt $n) { $s.Substring(0, $n - 1) + "…" } else { $s } }

function Format-Queue($q) {
    if (-not $q) { return (T "tray.queue.empty") }
    $parts = @($q.PSObject.Properties | ForEach-Object { "$($_.Name) $($_.Value)" })
    if ($parts.Count) { $parts -join ", " } else { (T "tray.queue.empty") }
}

# Числа для значка, подсказки и меню — считаются один раз за обновление, одним выражением.
# Manual — массив (@(…) вокруг всего: в PowerShell 5.1 одна задача из ConvertFrom-Json иначе не массив).
function Get-Counts($s) {
    $manual = @(if ($s -and $s.manual) { $s.manual | Where-Object { $_ } })
    $unread = if ($s -and $s.messages) { [int]$s.messages.unread } else { 0 }
    @{
        Manual = $manual
        NManual = $manual.Count
        Unread = $unread
        Running = @(if ($s -and $s.local) { $s.local.running | Where-Object { $_ } }).Count
        Busy = @(if ($s -and $s.busy) { $s.busy | Where-Object { $_ } }).Count
        Badge = $unread + $manual.Count
    }
}

# Подсказка значка (NotifyIcon.Text: не больше 63 знаков). Остановленный демон — первым, чтобы он не обрезался.
function Get-TipText($c, [bool]$alive) {
    $tail = if ($c.Busy -gt 0) { T "tray.tip.windows" @{ n = $c.Busy } } else { "" }
    $badge = if ($c.Badge -gt 0) { T "tray.tip.badge" @{ n = $c.Badge; unread = $c.Unread; manual = $c.NManual } } else { "" }
    if (-not $alive) {
        $t = T "tray.tip.stopped"
        if ($badge) { $t += "; $badge" }
        return Short ($t + $tail) 63
    }
    $head = (T "tray.tip.prefix") + " " + $(if ($badge) { "$badge; " } else { "" })
    $running = if ($c.Running -gt 0) { T "tray.tip.running" @{ n = $c.Running } } else { $null }
    $state = if ($running) { $running } else { T "tray.tip.alive" }
    $t = $head + $state + $tail
    if ($t.Length -gt 63) { $t = $head + $(if ($running) { $running } else { T "tray.tip.alive_short" }) + $tail }
    Short $t 63
}

function Update-Icon {
    $script:State = Get-State
    $s = $script:State
    if (-not $s) {
        $script:Counts = Get-Counts $null
        $notify.Icon = $Icons.gray; $notify.Text = Short (T "tray.win.tip_unknown") 63; return
    }
    if ($s.lang) { Set-Lang ([string]$s.lang) }
    $c = Get-Counts $s
    $script:Counts = $c
    $n = $c.Running
    if (-not $s.local.alive) { $notify.Icon = Get-CountIcon "red" 0 $c.Badge }
    elseif ($n -gt 0)        { $notify.Icon = Get-CountIcon "yellow" $n $c.Badge }
    else                     { $notify.Icon = Get-CountIcon "green" 0 $c.Badge }
    $notify.Text = Get-TipText $c ([bool]$s.local.alive)
    $new = @($s.messages.notify)
    if ($new.Count -gt 0 -and $new[0]) {
        $m = $new[0]
        $title = T "tray.notify.title" @{ sender = $m.from; machine = $m.machine }
        $body = if ($new.Count -gt 1) { "$(Short $m.text 180)`n$(T "tray.win.more" @{ n = ($new.Count - 1) })" } else { Short $m.text 220 }
        $notify.ShowBalloonTip(10000, $title, $body, [System.Windows.Forms.ToolTipIcon]::Info)
    }
}

function Confirm-Break {
    $n = if ($script:State) { @($script:State.local.running).Count } else { 0 }
    if ($n -eq 0) { return $true }
    $r = [System.Windows.Forms.MessageBox]::Show((T "tray.confirm.text" @{ n = $n }), (T "tray.win.daemon_caption"),
        [System.Windows.Forms.MessageBoxButtons]::OKCancel, [System.Windows.Forms.MessageBoxIcon]::Warning,
        [System.Windows.Forms.MessageBoxDefaultButton]::Button2)
    return $r -eq [System.Windows.Forms.DialogResult]::OK
}

function Stop-Daemon {
    New-Item -ItemType File -Path $Stopped -Force | Out-Null
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (Test-Path $Lock) {
        $daemonPid = (Get-Content $Lock -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($daemonPid) {
            $proc = Get-Process -Id $daemonPid -ErrorAction SilentlyContinue
            if ($proc -and $proc.ProcessName -like "python*") { Stop-Process -Id $daemonPid -Force -ErrorAction SilentlyContinue }
        }
        Remove-Item $Lock -ErrorAction SilentlyContinue
    }
}
function Start-Daemon {
    Remove-Item $Stopped -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
}

# Окна верхнего уровня: заголовок и hwnd — чтобы найти окно VS Code с папкой агента (как SlotBar).
Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class PultWin {
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern void SwitchToThisWindow(IntPtr h, bool alt);
    [DllImport("user32.dll")] static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    // Bring the window to the front past the Windows focus-stealing block: pressing Alt lifts the block.
    public static bool Raise(IntPtr h) {
        if (IsIconic(h)) ShowWindowAsync(h, 9);
        keybd_event(0x12, 0, 0, UIntPtr.Zero);
        keybd_event(0x12, 0, 2, UIntPtr.Zero);
        SetForegroundWindow(h);
        SwitchToThisWindow(h, true);
        System.Threading.Thread.Sleep(250);
        return GetForegroundWindow() == h;
    }
    public static List<string> Titles() {
        var list = new List<string>();
        EnumWindows((h, p) => {
            if (!IsWindowVisible(h)) return true;
            var sb = new StringBuilder(512);
            GetWindowText(h, sb, 512);
            if (sb.ToString().Contains("Visual Studio Code")) list.Add(sb.ToString());
            return true;
        }, IntPtr.Zero);
        return list;
    }
    public static IntPtr Find(string part) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((h, p) => {
            if (!IsWindowVisible(h)) return true;
            var sb = new StringBuilder(512);
            GetWindowText(h, sb, 512);
            string t = sb.ToString();
            if (t.Contains("Visual Studio Code") && t.IndexOf(part, StringComparison.OrdinalIgnoreCase) >= 0) { found = h; return false; }
            return true;
        }, IntPtr.Zero);
        return found;
    }
}
"@

function Open-VSCode([string]$folder) {
    # 1) окно VS Code с этой папкой уже открыто (в любом режиме — обычном или от администратора) — вперёд;
    # 2) нет — `code <папка>`; VS Code от администратора не даёт открыть окно обычному процессу — сказать словами.
    if (-not $folder) { return }
    $folder = $folder -replace '/', '\'
    $name = Split-Path $folder -Leaf
    $h = [PultWin]::Find($name)
    if ($h -ne [IntPtr]::Zero) {
        if (-not [PultWin]::Raise($h)) {
            [System.Windows.Forms.MessageBox]::Show((T "tray.win.vscode.no_front" @{ name = $name }), (T "tray.dialog.title")) | Out-Null
        }
        return
    }
    $titles = @([PultWin]::Titles())
    if ($titles.Count -gt 0) {
        # Окна VS Code есть, но ни в одном заголовке нет папки агента — показать, что нашлось
        $r = [System.Windows.Forms.MessageBox]::Show((T "tray.win.vscode.not_found" @{ name = $name; titles = ($titles -join "`n") }), (T "tray.dialog.title"), [System.Windows.Forms.MessageBoxButtons]::YesNo)
        if ($r -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    }
    $admin = Get-Process Code -ErrorAction SilentlyContinue | Where-Object {
        try { $null = $_.Handle; $false } catch { $true } }   # к процессу администратора доступа нет
    if ($admin) {
        [System.Windows.Forms.MessageBox]::Show((T "tray.win.vscode.admin" @{ folder = $folder }), (T "tray.dialog.title")) | Out-Null
        return
    }
    $code = (Get-Command code.cmd -ErrorAction SilentlyContinue).Source
    if (-not $code) {
        foreach ($c in @("$env:LOCALAPPDATA\Programs\Microsoft VS Code\bin\code.cmd", "$env:ProgramFiles\Microsoft VS Code\bin\code.cmd")) {
            if (Test-Path $c) { $code = $c; break }
        }
    }
    if ($code) { Start-Process -FilePath $code -ArgumentList "`"$folder`"" -WindowStyle Hidden }
    else { [System.Windows.Forms.MessageBox]::Show((T "tray.win.vscode.missing" @{ folder = $folder }), (T "tray.dialog.title")) | Out-Null }
}

function Open-File([string]$path) { if ($path -and (Test-Path $path)) { Start-Process notepad.exe -ArgumentList "`"$path`"" } }

function Add-Item($items, [string]$text, [scriptblock]$onClick = $null, [bool]$enabled = $true) {
    $mi = New-Object System.Windows.Forms.ToolStripMenuItem (Short $text)
    $mi.Enabled = $enabled
    if ($onClick) { $mi.Add_Click($onClick) }
    [void]$items.Add($mi)
    return $mi
}

function Remove-ManualTask($t) {
    # «Снять»: строка «ИТОГ: cancelled» в начало ответа — демон закроет задачу
    # статусом cancelled на следующем проходе (до 10 с) и отправит шину.
    $r = [System.Windows.Forms.MessageBox]::Show((T "tray.win.cancel.confirm" @{ id = $t.id; agent = $t.agent; title = $t.title }), (T "tray.dialog.title"),
        [System.Windows.Forms.MessageBoxButtons]::OKCancel, [System.Windows.Forms.MessageBoxIcon]::Question,
        [System.Windows.Forms.MessageBoxDefaultButton]::Button2)
    if ($r -ne [System.Windows.Forms.DialogResult]::OK) { return }
    $utf8 = New-Object System.Text.UTF8Encoding $false
    $old = if (Test-Path $t.answer) { [System.IO.File]::ReadAllText($t.answer, $utf8) } else { "" }
    [System.IO.File]::WriteAllText($t.answer, ((T "tray.win.cancel.line" @{ result = (T "result.word") }) + "`n`n$old"), $utf8)
    New-Item -ItemType File -Path $SyncReq -Force | Out-Null
    $notify.ShowBalloonTip(5000, (T "tray.dialog.title"), (T "tray.win.cancel.done" @{ id = $t.id }), [System.Windows.Forms.ToolTipIcon]::Info)
}

$NtfyPy = Join-Path $Fw "orchestrator\ntfy.py"
function Show-PhoneTopic {
    $topic = (Invoke-Py "`"$NtfyPy`" topic").Trim()
    if (-not $topic) { [System.Windows.Forms.MessageBox]::Show((T "tray.win.ntfy.none"), (T "tray.dialog.title")) | Out-Null; return }
    [System.Windows.Forms.Clipboard]::SetText($topic)
    [System.Windows.Forms.MessageBox]::Show((T "tray.win.ntfy.topic" @{ topic = $topic }), (T "tray.ntfy.title")) | Out-Null
}
function Import-Ntfy {
    $text = [System.Windows.Forms.Clipboard]::GetText()
    if (-not $text -or -not $text.Contains("sync_topic")) {
        [System.Windows.Forms.MessageBox]::Show((T "tray.win.ntfy.empty"), (T "tray.dialog.title")) | Out-Null; return
    }
    $tmp = [System.IO.Path]::GetTempFileName()
    [System.IO.File]::WriteAllText($tmp, $text, (New-Object System.Text.UTF8Encoding $false))
    $out = Invoke-Py "`"$NtfyPy`" import `"$tmp`""
    Remove-Item $tmp -ErrorAction SilentlyContinue
    [System.Windows.Forms.Clipboard]::Clear()
    [System.Windows.Forms.MessageBox]::Show($(if ($out) { T "tray.win.ntfy.ok" } else { T "tray.win.ntfy.bad" }), (T "tray.dialog.title")) | Out-Null
    Update-Icon
}

function Build-Menu {
    $menu.Items.Clear()
    $s = $script:State
    if (-not $s) {
        Add-Item $menu.Items (T "tray.win.state_unknown") $null $false | Out-Null
    } else {
        $loc = $s.local
        Add-Item $menu.Items (T "tray.title" @{ machine = "Windows" }) $null $false | Out-Null
        if ($loc.alive) {
            Add-Item $menu.Items (T "tray.daemon.running" @{ name = "Windows"; pid = $loc.pid }) $null $false | Out-Null
            if (-not $loc.status_known) { Add-Item $menu.Items (T "tray.daemon.no_status") $null $false | Out-Null }
            $run = @($loc.running | Where-Object { $_ })
            if ($run.Count) {
                Add-Item $menu.Items ("⚙ " + (T "tray.daemon.doing" @{ n = $run.Count })) $null $false | Out-Null
                foreach ($r in $run) {
                    $m = if ($r.minutes -ne $null) { ", $($r.minutes) $(T "tray.unit.min")" } else { "" }
                    Add-Item $menu.Items "      $($r.agent) — $($r.task)$m" $null $false | Out-Null
                }
            } else { Add-Item $menu.Items ("⚙ " + (T "tray.daemon.doing_none")) $null $false | Out-Null }
            Add-Item $menu.Items (T "tray.queue.line" @{ q = (Format-Queue $loc.queue) }) $null $false | Out-Null
            $paused = @($loc.paused | Where-Object { $_ })
            if ($paused.Count) { Add-Item $menu.Items (T "tray.paused" @{ list = ($paused -join ', ') }) $null $false | Out-Null }
            if ($loc.restart_pending) { Add-Item $menu.Items (T "tray.restart_pending") $null $false | Out-Null }
        } else {
            Add-Item $menu.Items (T "tray.daemon.stopped" @{ name = "Windows" }) $null $false | Out-Null
            if ($loc.stopped_by_owner) { Add-Item $menu.Items (T "tray.win.stopped_by_owner") $null $false | Out-Null }
            else { Add-Item $menu.Items (T "tray.win.watchdog") $null $false | Out-Null }
        }
        # Работа, данная прямо в окне агента (её демон не видит) — отметки window-busy-hook
        $busy = @($s.busy | Where-Object { $_ })
        if ($busy.Count) {
            Add-Item $menu.Items ("💬 " + (T "tray.busy" @{ n = $busy.Count })) $null $false | Out-Null
            foreach ($b in $busy) { Add-Item $menu.Items "      $($b.agent) — $($b.minutes) $(T "tray.unit.min")" $null $false | Out-Null }
        } else { Add-Item $menu.Items ("💬 " + (T "tray.busy_none")) $null $false | Out-Null }
    }
    [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    # Задачи «вручную»: агент подготовил план.
    # «Ждут «выполняй» (N)» → агент (k) → задача (дата, заголовок) → «Выполнять» (окно VS Code с папкой
    # агента выходит вперёд, текст задачи в буфере: новая сессия Claude → Ctrl+V), «План», «Снять…».
    # @(if …) — иначе одна задача разворачивается в объект без .Count (PowerShell 5.1)
    $cnt = Get-Counts $s   # то же число и то же выражение, что на значке
    $manual = @($cnt.Manual)
    if ($manual.Count -gt 0) {
        $waitRoot = Add-Item $menu.Items (T "tray.win.waiting" @{ n = $manual.Count })
        $waitRoot.Font = New-Object System.Drawing.Font($waitRoot.Font, [System.Drawing.FontStyle]::Bold)
        foreach ($g in ($manual | Group-Object agent | Sort-Object Name)) {
            $am = Add-Item $waitRoot.DropDownItems "$($g.Name) ($($g.Count))"
            foreach ($t in $g.Group) {
                $label = if ($t.date) { "$($t.date)  $($t.title)" } else { $t.title }
                $tm = Add-Item $am.DropDownItems "$label  ← $($t.from)"
                $run = Add-Item $tm.DropDownItems (T "tray.win.run") {
                    $info = $this.Tag
                    Open-VSCode $info.repo
                    [System.Windows.Forms.Clipboard]::SetText($info.prompt)
                    $notify.ShowBalloonTip(8000, (T "tray.win.run.title" @{ agent = $info.agent }), (T "tray.win.run.body"), [System.Windows.Forms.ToolTipIcon]::Info)
                }
                $run.Tag = $t
                $pi = Add-Item $tm.DropDownItems (T "tray.win.plan") { Open-File $this.Tag } ([bool]$t.plan)
                $pi.Tag = $t.plan
                $ci = Add-Item $tm.DropDownItems (T "tray.win.cancel.item") { Remove-ManualTask $this.Tag }
                $ci.Tag = $t
            }
        }
        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    }
    $alive = $s -and $s.local.alive
    if ($alive) {
        Add-Item $menu.Items (T "tray.act.restart") { New-Item -ItemType File -Path $Request -Force | Out-Null; Update-Icon } | Out-Null
        Add-Item $menu.Items (T "tray.act.hardrestart") { if (Confirm-Break) { Stop-Daemon; Start-Sleep 2; Start-Daemon; Start-Sleep 3; Update-Icon } } | Out-Null
        Add-Item $menu.Items (T "tray.act.stop") { if (Confirm-Break) { Stop-Daemon; Start-Sleep 1; Update-Icon } } | Out-Null
    } else {
        Add-Item $menu.Items (T "tray.act.start") { Start-Daemon; Start-Sleep 3; Update-Icon } | Out-Null
    }
    Add-Item $menu.Items (T "tray.act.log") { Open-File $Log } | Out-Null

    # Окна агентов, как в SlotBar: щелчок — окно VS Code с папкой агента поверх всех.
    # Сверху — управляющие этой машины (директор филиала, управляющие из настроек компании), ниже — остальные.
    $wins = @(if ($s) { $s.windows | Where-Object { $_ } })
    if ($wins.Count -gt 0) {
        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
        Add-Item $menu.Items (T "tray.windows.head") $null $false | Out-Null
        $others = $null
        foreach ($w in $wins) {
            if ($w.manager) {
                $mi = Add-Item $menu.Items "   $($w.agent)" { Open-VSCode $this.Tag }
                $mi.Font = New-Object System.Drawing.Font($mi.Font, [System.Drawing.FontStyle]::Bold)
            } else {
                if (-not $others) { $others = Add-Item $menu.Items ("   " + (T "tray.windows.others")) }
                $mi = Add-Item $others.DropDownItems $w.agent { Open-VSCode $this.Tag }
            }
            $mi.Tag = $w.repo
        }
    }
    [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    # Непрочитанные сообщения — пунктами главного меню, как на Mac; щелчок — сообщение в Блокноте
    if ($s) {
        foreach ($m in @($s.messages.items)) {
            if (-not $m -or -not $m.unread) { continue }
            $when = if ($m.ts.Length -ge 16) { $m.ts.Substring(5, 11).Replace("T", " ") } else { $m.ts }
            $mi = Add-Item $menu.Items "✉ $when $($m.from) ($($m.machine)): $(($m.text -split '\s+') -join ' ')" { Show-Message $this.Tag }
            $mi.Tag = $m.id
            $mi.Font = New-Object System.Drawing.Font($mi.Font, [System.Drawing.FontStyle]::Bold)
        }
        # в меню только последние сообщения; старые непрочитанные, не попавшие в список, — одной строкой
        $older = if ($s.messages.PSObject.Properties["unread_older"]) { [int]$s.messages.unread_older } else { 0 }
        if ($older -gt 0) { Add-Item $menu.Items ("✉ " + (T "tray.win.older" @{ n = $older })) { Show-Message } | Out-Null }
    }
    # Шина: обмен раз в минуту в свои полминуты; «Синхронизировать сейчас» — на следующем проходе (до 10 с)
    if ($alive) {
        $loc = $s.local
        if ($loc.sync_pending) { Add-Item $menu.Items (T "tray.sync.pending") $null $false | Out-Null }
        elseif ($null -ne $loc.bus_synced_sec) {
            $sec = [int]$loc.bus_synced_sec
            Add-Item $menu.Items (T "tray.sync.ago" @{ m = [math]::Floor($sec / 60); s = ($sec % 60) }) $null $false | Out-Null
        }
        Add-Item $menu.Items (T "tray.act.sync") {
            New-Item -ItemType File -Path $SyncReq -Force | Out-Null
            $notify.ShowBalloonTip(4000, (T "tray.dialog.title"), (T "tray.win.sync.done"), [System.Windows.Forms.ToolTipIcon]::Info)
            Update-Icon
        } | Out-Null
    }

    Add-Item $menu.Items (T "tray.act.write") { Send-Message } | Out-Null
    if ($s) {
        $nt = $s.ntfy
        $ntMenu = Add-Item $menu.Items (T "tray.ntfy.menu")
        if ($nt -and $nt.configured) {
            Add-Item $ntMenu.DropDownItems (T "tray.ntfy.subscribe") { Show-PhoneTopic } | Out-Null
            if ($nt.phone) { Add-Item $ntMenu.DropDownItems (T "tray.ntfy.phone_on") { Invoke-Py "`"$NtfyPy`" phone off" | Out-Null; Update-Icon } | Out-Null }
            else { Add-Item $ntMenu.DropDownItems (T "tray.ntfy.phone_off") { Invoke-Py "`"$NtfyPy`" phone on" | Out-Null; Update-Icon } | Out-Null }
            Add-Item $ntMenu.DropDownItems (T "tray.ntfy.test") { Invoke-Py "`"$NtfyPy`" test" | Out-Null } | Out-Null
        } else {
            Add-Item $ntMenu.DropDownItems (T "tray.win.ntfy.not_configured") $null $false | Out-Null
        }
        Add-Item $ntMenu.DropDownItems (T "tray.win.ntfy.import") { Import-Ntfy } | Out-Null
    }

    if ($s) {
        Add-Item $menu.Items (T "tray.win.act.show") { Show-Message } | Out-Null
        if ([int]$s.messages.unread -gt 0) { Add-Item $menu.Items (T "tray.act.readall") { Invoke-Py "`"$MsgPy`" seen all" | Out-Null; Update-Icon } | Out-Null }
        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    }

    if ($s) {
        $logMenu = Add-Item $menu.Items (T "tray.log.head")
        foreach ($line in @($s.local.log_tail)) { Add-Item $logMenu.DropDownItems $line $null $true | Out-Null }

        $tasks = Add-Item $menu.Items (T "tray.recent.head")
        $mark = @{ completed = (T "tray.win.mark.completed"); blocked = (T "tray.win.mark.blocked"); failed = (T "tray.win.mark.failed"); cancelled = (T "tray.win.mark.cancelled"); pending = (T "tray.win.mark.pending") }
        foreach ($t in @($s.recent)) {
            $cost = if ($t.cost -ne $null) { " `$" + ([double]$t.cost).ToString("0.00", [Globalization.CultureInfo]::InvariantCulture) } else { "" }
            $ts = if ($t.ts.Length -ge 16) { $t.ts.Substring(5, 11).Replace("T", " ") } else { $t.ts }
            $label = if ($t.headline) { "$($mark[$t.status]) $ts $($t.headline)" } else { "$($mark[$t.status]) $ts $($t.agent) $($t.task_id)$cost" }
            $item = Add-Item $tasks.DropDownItems $label { Open-File $this.Tag }
            $item.Tag = $t.open
        }

        [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
        $o = $s.other
        if (-not $o.known) {
            Add-Item $menu.Items (T "tray.other.unknown" @{ name = "Mac" }) $null $false | Out-Null
        } else {
            $state = if ($o.alive) { T "tray.other.alive" } else { T "tray.other.dead" }
            $mac = Add-Item $menu.Items (T "tray.other.state" @{ name = "Mac"; state = $state; age = $o.age_min })
            # цвет — картинкой пункта: эмодзи 🟢/🔴 в меню Windows рисуются без цвета
            $mac.Image = if ($o.alive) { $MenuDots.green } else { $MenuDots.red }
            $names = (@($o.running) | ForEach-Object { $_.agent }) -join ", "
            if (-not $names) { $names = T "tray.other.nobody" }
            Add-Item $mac.DropDownItems (T "tray.other.running" @{ names = $names }) $null $true | Out-Null
            Add-Item $mac.DropDownItems (T "tray.queue.line" @{ q = (Format-Queue $o.queue) }) $null $true | Out-Null
            [void]$mac.DropDownItems.Add((New-Object System.Windows.Forms.ToolStripSeparator))
            foreach ($line in @($o.log_tail)) { Add-Item $mac.DropDownItems $line $null $true | Out-Null }
        }
    }
    [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
    Add-Item $menu.Items (T "tray.win.close") { $notify.Visible = $false; [System.Windows.Forms.Application]::Exit() } | Out-Null
}

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.ContextMenuStrip = $menu
$notify.Visible = $true
$menu.Add_Opening({ Update-Icon; Build-Menu })
# Левый щелчок открывает то же меню. ShowContextMenu у NotifyIcon закрытый —
# через отражение: так меню закрывается, когда фокус уходит. Двойной щелчок больше ничего не делает
# (журнал — пунктом меню «Открыть журнал»).
$ShowMenu = [System.Windows.Forms.NotifyIcon].GetMethod("ShowContextMenu", [System.Reflection.BindingFlags]"Instance,NonPublic")
$notify.Add_MouseUp({
    param($sender, $e)
    if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left -and $ShowMenu) { $ShowMenu.Invoke($notify, $null) }
})

# Самообновление: файл значка изменился (git pull клона pm) — запустить новую копию и выйти,
# владельцу не нужно повторять install-tray.ps1.
$script:Stamp = (Get-Item $PSCommandPath).LastWriteTimeUtc
function Restart-IfUpdated {
    $now = (Get-Item $PSCommandPath -ErrorAction SilentlyContinue).LastWriteTimeUtc
    if (-not $now -or $now -eq $script:Stamp) { return }
    Start-Process powershell.exe -WindowStyle Hidden -ArgumentList "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -STA -File `"$PSCommandPath`""
    $notify.Visible = $false
    [System.Windows.Forms.Application]::Exit()
}

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 15000
$timer.Add_Tick({ Restart-IfUpdated; Update-Icon })
$timer.Start()
Update-Icon
Build-Menu
[System.Windows.Forms.Application]::Run()
$notify.Visible = $false
