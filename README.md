# PTT Tray — Mouse Push-To-Talk

A small Linux utility that turns a mouse button into a Push-To-Talk switch: the microphone stays muted at all times and only opens while the button is held down.

Runs in the system tray, with an icon showing the current mic state.

## Features

- Push-to-talk on any mouse button (via `evdev`)
- Pick the trigger button directly from the menu ("Set button")
- Choose which microphone is controlled, from a list of available audio sources
- Pause mode: mic forced open, button temporarily disabled
- Persistent configuration (chosen button and mic are remembered)
- The mic is automatically unmuted when the program exits

## Dependencies

### System packages (pacman)

```bash
sudo pacman -S python python-pyqt6 python-evdev pipewire-pulse
```

| Package | Role |
|---|---|
| `python` | Python interpreter |
| `python-pyqt6` | GUI (tray icon, menus) |
| `python-evdev` | Low-level mouse event reading |
| `pipewire-pulse` | Provides `pactl`, used to mute/list microphones |

> If you're still on classic PulseAudio (no PipeWire), replace `pipewire-pulse` with `pulseaudio`.

### Permissions

The script reads directly from `/dev/input/by-id/...`, which requires belonging to the `input` group:

```bash
sudo usermod -aG input $USER
```

Log out/log back in (or reboot) for the group change to take effect.

## Installation

```bash
git clone <repo-url>
cd <repo-name>

sudo pacman -S python python-pyqt6 python-evdev pipewire-pulse
sudo usermod -aG input $USER
```

Restart your session, then run the script:

```bash
python ptt_tray.py
```

## Configuration

Before the first run, open `ptt_tray.py` and set the `DEVICE` constant to your mouse's path:

```bash
ls -l /dev/input/by-id/ | grep -i mouse
```

Copy the matching path into:

```python
DEVICE = "/dev/input/by-id/usb-XXXXX-event-mouse"
```

The trigger button and selected microphone are then configured directly from the tray icon's menu (right-click):

- **Set button** → click, then press the desired mouse button
- **Choose microphone** → list of available mics, click to select
- **Pause** → temporarily suspends push-to-talk (mic stays open, button inactive)

These choices are saved automatically to `ptt_config.json`, created next to the script.

## Autostart (optional)

To start the script on login, create a systemd user service:

```ini
# ~/.config/systemd/user/ptt-tray.service
[Unit]
Description=Push-To-Talk Tray

[Service]
ExecStart=/usr/bin/python /path/to/ptt_tray.py
Restart=on-failure

[Install]
WantedBy=default.target
```

Then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now ptt-tray.service
```

## License

This project is licensed under the GNU GPLv3 — see the LICENSE file for details.
