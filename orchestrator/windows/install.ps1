# Демон компании на Windows-машине («запускай демона»).
#
# Что делает (и только это):
#   1. проверяет git, python, claude, gitleaks;
#   2. клонирует фреймворк Ship of One в <Work>\ship-of-one (код демона, Пульта, хуков) и экземпляр
#      компании в <Work>\<CompanyName> (реестр и протокол; демон только читает его); записывает,
#      где компания: %APPDATA%\company-daemon\company.json;
#   3. ставит переменные ORCH_MACHINE=windows и ORCH_BUS=<Work>\company-bus (уже склонирована);
#   4. ставит в шину хук pre-push (gitleaks проверяет каждую отправку);
#   5. пробный проход демона без запуска агентов (--dry-run);
#   6. регистрирует демон в Планировщике заданий: запуск при входе в систему, без окна;
#   7. ставит Пульт и сторожа из фреймворка (install-tray.ps1).
# Повторный запуск безопасен: переводит машину со старого расположения кода на фреймворк.
#
# Не трогает: папки проектов агентов, их настройки .claude, ~/.claude,
# плагины, память. Ключей и паролей не создаёт.
#
# Запуск (PowerShell, от своего пользователя, не администратора):
#   Set-ExecutionPolicy -Scope Process Bypass; <Work>\ship-of-one\orchestrator\windows\install.ps1 `
#       -Work <папка> -CompanyRepo <адрес git компании> -CompanyName <папка компании> -FrameworkRepo <адрес git фреймворка>
#   (первый раз фреймворк клонируется руками: git clone <FrameworkRepo> <Work>\ship-of-one)
#   Команда своей компании с её значениями — в <компания>\sho1\README.md.
# Снять: Unregister-ScheduledTask -TaskName "Company daemon"

param(
    [Parameter(Mandatory)] [string]$Work,
    [Parameter(Mandatory)] [string]$CompanyRepo,
    [Parameter(Mandatory)] [string]$CompanyName,
    [Parameter(Mandatory)] [string]$FrameworkRepo
)
$ErrorActionPreference = "Stop"
$Pm   = Join-Path $Work $CompanyName
$Fw   = Join-Path $Work "ship-of-one"
$Bus  = Join-Path $Work "company-bus"
# Тексты — из каталогов orchestrator\locales (ключи winst.*), помощник — orchestrator\i18n.ps1. До записи настроек компании
# язык — ORCH_LANG или ru; потом его говорит i18n.py (язык компании).
. (Join-Path (Split-Path $PSScriptRoot) "i18n.ps1")

function Need($cmd, $hint) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Write-Host (T "winst.need" @{ cmd = $cmd; hint = $hint }) -ForegroundColor Yellow
        $script:missing = $true
    }
}
$missing = $false
Need git      "winget install Git.Git"
Need python   "winget install Python.Python.3.13"
Need claude   "irm https://claude.ai/install.ps1 | iex"
Need gitleaks (T "winst.hint.gitleaks")
if ($missing) { Write-Host (T "winst.install_missing"); exit 1 }
if (-not (Test-Path (Join-Path $Bus ".git"))) { Write-Host (T "winst.no_bus" @{ bus = $Bus }); exit 1 }

# 2. Клоны: экземпляр компании и фреймворк
if (-not (Test-Path (Join-Path $Pm ".git"))) {
    git clone -q $CompanyRepo $Pm
} else {
    git -C $Pm pull --ff-only -q
}
if (-not (Test-Path (Join-Path $Fw ".git"))) {
    git clone -q $FrameworkRepo $Fw
} else {
    git -C $Fw pull --ff-only -q
}
$cfgDir = Join-Path $env:APPDATA "company-daemon"
New-Item -ItemType Directory -Force $cfgDir | Out-Null
$company = '{"root": "' + ($Pm -replace '\\', '/') + '"}'
[IO.File]::WriteAllText((Join-Path $cfgDir "company.json"), $company, (New-Object Text.UTF8Encoding $false))
Update-LangFromPython (Get-Command python).Source
Write-Host (T "winst.company" @{ pm = $Pm; cfg = "$cfgDir\company.json" })
git -C $Bus pull -q

# 3. Переменные (для Планировщика и новых окон)
[Environment]::SetEnvironmentVariable("ORCH_MACHINE", "windows", "User")
[Environment]::SetEnvironmentVariable("ORCH_BUS", $Bus, "User")
$env:ORCH_MACHINE = "windows"
$env:ORCH_BUS = $Bus

# 4. Хук pre-push в шину: python, а не python3 (на Windows python3 — заглушка Магазина)
$hookDir = Join-Path $Bus ".git\hooks"
$check = (Join-Path $Fw "orchestrator\hooks\pre_push.py") -replace '\\', '/'
$hook = "#!/bin/sh`n# company-security-pre-push`nexec python `"$check`" `"`$@`"`n"
[IO.File]::WriteAllText((Join-Path $hookDir "pre-push"), $hook, (New-Object Text.UTF8Encoding $false))
Write-Host (T "winst.hook_installed")

# 5. Пробный проход: только показать, что демон видит
$py = (Get-Command python).Source
& $py (Join-Path $Fw "orchestrator\daemon.py") --dry-run
Write-Host (T "winst.dry_end")

# 6. Демон в Планировщике: pythonw — без окна; журнал пишет сам демон
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$Fw\orchestrator\daemon.py`"" -WorkingDirectory $Pm
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 365) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
# Старый демон (если код был внутри компании) остановить: новый возьмёт его задачи после перезапуска
Stop-ScheduledTask -TaskName "Company daemon" -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*orchestrator*daemon.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Register-ScheduledTask -TaskName "Company daemon" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Company daemon"
Start-Sleep -Seconds 15
Write-Host (T "winst.started" @{ log = "$Pm\orchestrator\daemon.log" })
Get-Content (Join-Path $Pm "orchestrator\daemon.log") -Tail 10 -ErrorAction SilentlyContinue
# 7. Пульт и сторож — из фреймворка (старые задачи Планировщика перезапишутся)
& (Join-Path $Fw "orchestrator\tray\windows\install-tray.ps1")
# 8. Хуки окон Claude Code этой машины: «окно работает» (для Пульта) и слежка за Пультом в окнах
#    управляющих (директор филиала и др. из реестра). Копии настроек — рядом, повтор ничего не меняет.
& $py (Join-Path $Fw "orchestrator\install-busy-hook")
& $py (Join-Path $Fw "orchestrator\install-director-hook")
# 9. Самодиагностика: что работает, а что надо донастроить (ничего не меняет). Код выхода установку не прерывает.
Write-Host (T "winst.doctor")
$ErrorActionPreference = "Continue"
& $py (Join-Path $Fw "orchestrator\doctor")
Write-Host (T "winst.doctor_again" @{ cmd = "python `"$Fw\orchestrator\doctor`"" })
