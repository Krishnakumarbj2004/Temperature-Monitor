# Thermal G15
A read-only, native desktop hardware monitor for Fedora Linux and other Linux distributions. No elevated permissions, no service, no web server, no firmware writes. Uses Python/Tkinter for the dark desktop UI.

## Run on Fedora
```sh
sudo dnf install python3-tkinter lm_sensors libnotify
python3 thermal_monitor.py
```
Only `python3-tkinter` is mandatory for the GUI; `lm_sensors` is for independent verification and `libnotify` provides `notify-send` for alerts. Run as your regular user. For NVIDIA, enable polling in Settings if `nvidia-smi` works; polling can wake the discrete GPU and consume power. No driver is installed or altered by the app.

Optional application launcher: `bash install.sh` (no sudo). Uninstall the launcher and installed script with `rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/thermal-g15.desktop" "$HOME/.local/share/thermal-g15/thermal_monitor.py"`. Settings are kept in `$XDG_CONFIG_HOME/thermal-g15/settings.json` (defaults to `~/.config/thermal-g15/settings.json`).

## Check actual hardware
```sh
sensors
nvidia-smi
python3 thermal_monitor.py --check --nvidia
```
If fan RPM is absent, optionally check `lsmod | grep dell_smm_hwmon` and `modinfo dell_smm_hwmon`. A supported driver can be loaded manually with `sudo modprobe dell_smm_hwmon`; do not force an unsupported model or override BIOS controls. The monitor cannot expose sensors that the kernel/firmware does not expose. Battery, RAM, iGPU, VRAM temperature, motherboard and fan RPM availability vary by model and driver. NVIDIA VRAM usage is not VRAM temperature. Duplicate physical measurements may exist across different interfaces; card values are the highest reading, not an average. `0 RPM` is legitimate. The thresholds are editable alert heuristics, not hardware guarantees. The lower hardware limits win if reported. Notifications are best effort through the desktop session, with a 60-second repeat cooldown and immediate escalation to critical. Monitoring stops when the application is closed. CSV retains at most the preceding hour; statistics are session-wide. Demo mode uses simulated data and preloaded 15 minutes of history; no demo notifications or saved demo settings.

## Validation
```sh
python3 -m py_compile thermal_monitor.py
python3 -m unittest -v test_monitor.py
python3 thermal_monitor.py --demo
# Optional automated GUI check (requires Xvfb on a headless machine):
xvfb-run -a python3 smoke_gui.py
```
Automated tests passed on a Debian Linux container, Python 3.13, with mocked sysfs and NVIDIA output; the native GUI smoke test passed using Xvfb. No actual Dell G15 or Fedora machine was available for hardware verification. The installer has been syntax checked. Actual sensor access, notification delivery and the Fedora launcher should be verified locally.
