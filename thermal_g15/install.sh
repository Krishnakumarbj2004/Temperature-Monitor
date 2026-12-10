#!/usr/bin/env bash
set -euo pipefail
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if ! /usr/bin/python3 -c 'import tkinter' >/dev/null 2>&1; then
    printf '%s\n' 'Install the required Fedora package: sudo dnf install python3-tkinter' >&2
    exit 1
fi
app_dir="$HOME/.local/share/thermal-g15"
entries="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$app_dir" "$entries"
install -m 755 "$source_dir/thermal_monitor.py" "$app_dir/thermal_monitor.py"
# Escape characters with special meaning to the desktop entry Exec field.
exec_path="${app_dir}/thermal_monitor.py"
exec_path="${exec_path//\\/\\\\}"; exec_path="${exec_path//\"/\\\"}"; exec_path="${exec_path//\$/\\\$}"; exec_path="${exec_path//\`/\\\`}"; exec_path="${exec_path//%/%%}"
cat > "$entries/thermal-g15.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Thermal G15
Comment=Read-only hardware temperature monitor
Exec=/usr/bin/python3 "$exec_path"
Icon=utilities-system-monitor
Terminal=false
Categories=System;Monitor;
StartupNotify=true
EOF
printf 'Installed. Open Thermal G15 from the application menu.\n'
