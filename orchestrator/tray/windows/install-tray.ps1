# «Пульт» — значок демона в трее Windows и сторож демона.
# Ставит две задачи Планировщика:
#   «Company daemon tray»     — при входе в систему запускает tray.ps1 без окна (запущенный значок
#                               перезапускается — так подхватывается новая версия);
#   «Company daemon watchdog» — раз в 5 минут pythonw watchdog.py: демон упал — подтянуть код и поднять.
# Сам демон («Company daemon») не трогает. Повторный запуск скрипта безопасен.
#
# Запуск (PowerShell, от своего пользователя):
#   Set-ExecutionPolicy -Scope Process Bypass; <фреймворк>\orchestrator\tray\windows\install-tray.ps1
# Снять: Unregister-ScheduledTask -TaskName "Company daemon tray"; Unregister-ScheduledTask -TaskName "Company daemon watchdog"

$ErrorActionPreference = "Stop"
$Tray = Join-Path $PSScriptRoot "tray.ps1"
# Тексты — из каталогов orchestrator\locales (ключи winst.*), помощник — orchestrator\i18n.ps1
. (Join-Path (Split-Path (Split-Path $PSScriptRoot)) "i18n.ps1")
if (-not (Test-Path $Tray)) { Write-Host (T "winst.no_file" @{ path = $Tray }); exit 1 }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { Write-Host (T "winst.no_python"); exit 1 }

# Проверка: trayinfo отвечает
$check = & python (Join-Path (Split-Path $PSScriptRoot) "trayinfo.py") --json | ConvertFrom-Json
if ($check.lang) { Set-Lang ([string]$check.lang) }   # язык компании — от trayinfo.py (тот же порядок выбора, что в i18n.py)
Write-Host $(if ($check.local.alive) { T "winst.tray.daemon_up" @{ pid = $check.local.pid } } else { T "winst.tray.daemon_down" })

$ps = (Get-Command powershell.exe).Source
$arg = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -STA -File `"$Tray`""
$action = New-ScheduledTaskAction -Execute $ps -Argument $arg
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 365) -MultipleInstances IgnoreNew
Stop-ScheduledTask -TaskName "Company daemon tray" -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName "Company daemon tray" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Company daemon tray"

# Сторож: pythonw — без окна; каждые 5 минут, бессрочно
$py = (Get-Command python).Source
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }
$Orch = Split-Path (Split-Path $PSScriptRoot)          # <фреймворк>\orchestrator
$watch = Join-Path $Orch "windows\watchdog.py"
if (-not (Test-Path $watch)) { Write-Host (T "winst.no_file" @{ path = $watch }); exit 1 }
$wAction = New-ScheduledTaskAction -Execute $pyw -Argument "`"$watch`"" -WorkingDirectory (Split-Path $Orch)
$wTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$wSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName "Company daemon watchdog" -Action $wAction -Trigger $wTrigger -Settings $wSettings -Force | Out-Null
Write-Host (T "winst.tray.watchdog")
Write-Host (T "winst.tray.icon")
