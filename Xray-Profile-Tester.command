#!/bin/sh
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
    echo "Для запуска нужен Python 3.9 или новее."
    status=1
else
    python3 -m xray_profile_tester
    status=$?
fi
if [ -t 0 ]; then
    printf '\nНажмите Enter, чтобы закрыть окно. '
    read -r answer
fi
exit "$status"
