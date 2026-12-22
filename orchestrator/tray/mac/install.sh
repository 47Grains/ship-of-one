#!/bin/bash
# Значок демона в строке меню Mac.
# Нужен SwiftBar (бесплатный, с открытым кодом): brew install --cask swiftbar
# Запуск: orchestrator/tray/mac/install.sh
# Снять: orchestrator/pult --remove (или rm -rf ~/.company-tray и выйти из SwiftBar).
# Обычно запускается через orchestrator/pult (он же умеет --check и --remove).
# ORCH_SERVICE_CALLS=off — только записать файлы плагина, SwiftBar не трогать (тесты).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$HOME/.company-tray"
PLUGINS="$DIR/plugins"
# Тексты — из каталогов orchestrator/locales (ключи tray.install.*)
T() { python3 "$HERE/../../i18n.py" get "$@" 2>/dev/null || echo "$1"; }
APP=""
if [ -n "${ORCH_SWIFTBAR_APP+x}" ]; then CANDIDATES=("$ORCH_SWIFTBAR_APP"); else CANDIDATES=(/Applications/SwiftBar.app "$HOME/Applications/SwiftBar.app"); fi
for c in "${CANDIDATES[@]}"; do
    [ -n "$c" ] && [ -d "$c" ] && { APP="$c"; break; }
done
[ -n "$APP" ] || { T tray.install.no_swiftbar; exit 1; }
mkdir -p "$PLUGINS"
# PATH окна владельца: SwiftBar его не наследует, а демону нужны python3 и claude
printf 'export PATH=%q\n' "$PATH" > "$DIR/env.sh"
PY="$(command -v python3)"
cat > "$PLUGINS/company-daemon.10s.sh" <<PLUG
#!/bin/bash
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>false</swiftbar.hideSwiftBar>
. "$DIR/env.sh"
exec "$PY" "$HERE/../trayinfo.py" --swiftbar
PLUG
chmod +x "$PLUGINS/company-daemon.10s.sh" "$HERE/action.sh"
if [ "${ORCH_SERVICE_CALLS:-on}" = off ]; then
    T tray.install.written dir="$PLUGINS"
    exit 0
fi
defaults write com.ameba.SwiftBar PluginDirectory -string "$PLUGINS"
pkill -x SwiftBar 2>/dev/null || true
sleep 1
open "$APP"
T tray.install.done dir="$PLUGINS"
T tray.install.login
