#!/bin/zsh -f
set -eu
cd -- "${0:A:h}"
path=("${(@M)path:#/*}" /opt/homebrew/bin /usr/local/bin "$HOME/.local/bin")
export PATH
if ! command -v python3 >/dev/null 2>&1; then
  print -ru2 'Установка не начата. Нужен Python 3.9 или новее.'
  exit 1
fi
exec python3 -I -B ./install.py --tools --apply "$@"
