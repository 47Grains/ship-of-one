#!/bin/bash
# Ставит хук pre-push (проверка безопасности) в репозитории.
#   orchestrator/hooks/install.sh <путь к репозиторию> [...]
#   orchestrator/hooks/install.sh --all     все git-репозитории в папке проектов (ORCH_PROJECTS или папка над компанией)
# Хук — короткая обёртка: сама проверка живёт в pre_push.py, правится в одном месте.
# Чужой pre-push не перезаписывает: сообщает и пропускает.
set -u
CHECK="$(cd "$(dirname "$0")" && pwd)/pre_push.py"
MARK="# company-security-pre-push"
# Тексты — из каталогов orchestrator/locales (ключи hooks.*)
# Интерпретатор: python3, если он настоящий (на Windows python3 — заглушка Магазина: код ≠ 0), иначе python.
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys' >/dev/null 2>&1; then PY="$c"; break; fi
done
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) WIN=1 ;; *) WIN=0 ;; esac
# В записанный хук: на Windows — полный путь к python (как repohook._hook_body), иначе env python3.
if [ "$WIN" = 1 ] && [ -n "$PY" ]; then
  HOOKPY="\"$("$PY" -c 'import sys; print(sys.executable.replace(chr(92), "/"))')\""
else
  HOOKPY="/usr/bin/env python3"
fi
T() { "${PY:-python3}" "$(dirname "$0")/../i18n.py" get "$@" 2>/dev/null || echo "$1"; }

install_one() {
  local repo="$1"
  local gitdir
  gitdir=$(git -C "$repo" rev-parse --git-dir 2>/dev/null) || { T hooks.skip_not_git repo="$repo"; return; }
  [[ "$gitdir" = /* ]] || gitdir="$repo/$gitdir"
  if [ -n "$(git -C "$repo" config core.hooksPath)" ]; then
    T hooks.skip_hookspath repo="$repo"; return
  fi
  local hook="$gitdir/hooks/pre-push"
  if [ -f "$hook" ] && ! grep -q "$MARK" "$hook"; then
    T hooks.skip_foreign repo="$repo"; return
  fi
  mkdir -p "$gitdir/hooks"
  cat > "$hook" <<EOF
#!/bin/sh
$MARK
exec $HOOKPY "$CHECK" "\$@"
EOF
  chmod +x "$hook"
  T hooks.installed repo="$repo"
}

if [ "${1:-}" = "--all" ]; then
  PROJ="${ORCH_PROJECTS:-$(dirname "$("${PY:-python3}" "$(dirname "$0")/../company.py")")}"
  find "$PROJ" -maxdepth 3 -name .git -type d 2>/dev/null | sed 's|/.git$||' | sort |
  while read -r d; do
    git -C "$d" remote get-url origin >/dev/null 2>&1 && install_one "$d"
  done
else
  for r in "$@"; do install_one "$r"; done
fi
