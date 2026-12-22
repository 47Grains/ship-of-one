#!/bin/bash
# Действия из меню значка (SwiftBar). Окружение (PATH с python3 и claude) — env.sh,
# его пишет install.sh из окна владельца: у SwiftBar свой, урезанный PATH.
#   action.sh start | restart | hardrestart | stop | log | write | readall | show [id] | sync | window ПАПКА
#             | ntfy-init | ntfy-show | ntfy-phone-on | ntfy-phone-off | ntfy-test | ntfy-export
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "$HOME/.company-tray/env.sh" ] && . "$HOME/.company-tray/env.sh"
FW="$(cd "$HERE/../../.." && pwd)"                            # фреймворк Ship of One (код)
ROOT="$(python3 "$FW/orchestrator/company.py")" || exit 1     # экземпляр компании
CTL="$FW/orchestrator/ctl"
MSG="$FW/orchestrator/msg"
# Тексты — из каталогов orchestrator/locales (ключи tray.*): язык тот же, что у Пульта
T() { python3 "$FW/orchestrator/i18n.py" get "$@" 2>/dev/null || echo "$1"; }

confirm() {   # агенты работают — спросить, их работа оборвётся; $1 — подпись кнопки подтверждения
    local n
    n="$(python3 "$HERE/../trayinfo.py" --running-count 2>/dev/null || echo 0)"
    [ "${n:-0}" -gt 0 ] || return 0
    [ "$(osascript -e 'on run argv
button returned of (display dialog (item 1 of argv) buttons {item 2 of argv, item 3 of argv} default button (item 2 of argv) with icon caution)
end run' "$(T tray.confirm.text n="$n")" "$(T tray.cancel)" "$1" 2>/dev/null)" = "$1" ]
}

case "${1:-}" in
    start)       "$CTL" start ;;
    restart)     if pgrep -f "orchestrator/daemon.py" >/dev/null; then
                     touch "$ROOT/orchestrator/restart.request"
                 else
                     "$CTL" start
                 fi ;;
    hardrestart) confirm "$(T tray.act.hardrestart)" && { "$CTL" stop; "$CTL" start; } ;;
    stop)        confirm "$(T tray.act.stop)" && "$CTL" stop ;;
    log)         open -a Console "$ROOT/orchestrator/daemon.log" ;;
    write)       # кому и что — диалогами; текст идёт в msg аргументом, не в код osascript
                 all_word="$(T tray.to.all)"
                 to="$(osascript -e 'on run argv
choose from list {item 1 of argv, "Windows", "Mac"} with title (item 2 of argv) with prompt (item 3 of argv) default items {item 1 of argv}
end run' "$all_word" "$(T tray.dialog.title)" "$(T tray.write.to)" 2>/dev/null)"
                 case "$to" in "$all_word") to=all ;; Windows) to=windows ;; Mac) to=mac ;; *) exit 0 ;; esac
                 text="$(osascript -e 'on run argv
text returned of (display dialog (item 1 of argv) default answer "" with title (item 2 of argv) buttons {item 3 of argv, item 4 of argv} default button (item 4 of argv) cancel button (item 3 of argv))
end run' "$(T tray.write.message)" "$(T tray.dialog.title)" "$(T tray.cancel)" "$(T tray.send)" 2>/dev/null)" || exit 0
                 [ -n "$text" ] || exit 0
                 # отказ (например, текст длиннее предела) — не молча: причина на экран, текст в буфер, чтобы не пропал
                 if ! out="$(python3 "$MSG" send --to "$to" --from "$(T daemon.sender.owner)" "$text" 2>&1)"; then
                     printf '%s' "$text" | pbcopy
                     osascript -e 'on run argv
display dialog (item 1 of argv) & return & return & (item 2 of argv) buttons {item 3 of argv} default button (item 3 of argv) with title (item 4 of argv) with icon caution
end run' "$out" "$(T tray.msg.too_long_kept)" "$(T tray.done)" "$(T tray.dialog.title)" >/dev/null 2>&1
                 fi ;;
    readall)     python3 "$MSG" seen all ;;
    sync)        touch "$ROOT/orchestrator/sync.request" ;;   # демон обменяется с шиной на следующем проходе
    window)      # окно VS Code с этой папкой выходит вперёд; не открыто — откроется
                 [ -d "${2:-}" ] && open -a "Visual Studio Code" "$2" ;;
    ntfy-init)   python3 "$FW/orchestrator/ntfy.py" init >/dev/null; "$0" ntfy-show ;;
    ntfy-show)   # название канала для телефона — только на экран и в буфер, не в шину
                 topic="$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import ntfy; print(ntfy.load()["owner_topic"])' "$FW/orchestrator")" || exit 0
                 printf '%s' "$topic" | pbcopy
                 osascript -e 'on run argv
display dialog (item 2 of argv) & return & return & (item 1 of argv) buttons {item 3 of argv} default button (item 3 of argv) with title (item 4 of argv)
end run' "$topic" "$(T tray.ntfy.topic_mac)" "$(T tray.done)" "$(T tray.ntfy.title)" >/dev/null 2>&1 ;;
    ntfy-phone-on)  python3 "$FW/orchestrator/ntfy.py" phone on >/dev/null ;;
    ntfy-phone-off) python3 "$FW/orchestrator/ntfy.py" phone off >/dev/null ;;
    ntfy-test)   python3 "$FW/orchestrator/ntfy.py" test >/dev/null ;;
    ntfy-export) # настройки ntfy — в буфер, вставить на Windows: Пульт → «Мгновенный обмен: вставить настройки»
                 python3 "$FW/orchestrator/ntfy.py" export | tr -d '\n' | pbcopy
                 osascript -e 'on run argv
display notification (item 1 of argv) with title (item 2 of argv)
end run' "$(T tray.ntfy.exported)" "$(T tray.dialog.title)" ;;
    show)        # одно сообщение (или все без id) — в TextEdit, оттуда можно копировать
                 f="$(python3 "$MSG" export ${2:+"$2"})" && open -e "$f" ;;
esac
