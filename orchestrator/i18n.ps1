# Тексты для человека в PowerShell-скриптах: каталоги orchestrator\locales\<язык>.json — те же файлы, что читает i18n.py
# (UTF-8, Windows PowerShell 5.1: ConvertFrom-Json). Отдельного формата нет, копий каталога нет.
#
# Подключение (в начале скрипта, в области видимости скрипта):  . (Join-Path <папка orchestrator> "i18n.ps1")
#   T "ключ"                       текст на текущем языке
#   T "ключ" @{ имя = значение }   текст с подстановками {имя}; {{ и }} — настоящие скобки (как str.format в i18n.py)
#   Set-Lang "en"                  сменить язык ("ru" | "en" | "uk"; другое — игнорируется)
#   Update-LangFromPython $python  узнать язык у i18n.py (тот же порядок выбора, что у всех команд)
# Язык по умолчанию — переменная ORCH_LANG, иначе ru. Нет ключа в языке — берётся ru, нет и там — сам ключ.
$script:Here = $PSScriptRoot
$script:Locales = Join-Path $script:Here "locales"
$script:Langs = @("ru", "en", "uk")
$script:Lang = if ($script:Langs -contains $env:ORCH_LANG) { $env:ORCH_LANG } else { "ru" }
$script:Catalogs = @{}

function Set-Lang([string]$lang) {
    if ($script:Langs -contains $lang) { $script:Lang = $lang }
}

function Get-Catalog([string]$lang) {
    if (-not $script:Catalogs.ContainsKey($lang)) {
        $h = @{}
        try {
            $o = [System.IO.File]::ReadAllText((Join-Path $script:Locales "$lang.json"), [System.Text.Encoding]::UTF8) | ConvertFrom-Json
            foreach ($p in $o.PSObject.Properties) { $h[$p.Name] = $p.Value }
        } catch { }
        $script:Catalogs[$lang] = $h
    }
    return $script:Catalogs[$lang]
}

function T([string]$key, [hashtable]$kw = @{}) {
    $v = (Get-Catalog $script:Lang)[$key]
    if ($null -eq $v) { $v = (Get-Catalog "ru")[$key] }
    if ($null -eq $v) { return $key }
    if ($v -is [array]) { $v = $v[0] }
    [regex]::Replace([string]$v, '\{\{|\}\}|\{(\w+)\}', {
        param($m)
        if ($m.Value -eq '{{') { '{' }
        elseif ($m.Value -eq '}}') { '}' }
        elseif ($kw.ContainsKey($m.Groups[1].Value)) { [string]$kw[$m.Groups[1].Value] }
        else { $m.Value }
    }.GetNewClosure())
}

function Update-LangFromPython([string]$python) {
    if (-not $python) { return }
    try {
        $out = (& $python (Join-Path $script:Here "i18n.py") 2>$null | Select-Object -First 1)
        if ($out) { Set-Lang ([string]$out).Trim() }
    } catch { }
}
