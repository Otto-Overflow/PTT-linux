#!/usr/bin/env python3

import sys
import json
import subprocess
from pathlib import Path

from evdev import InputDevice, ecodes

from PyQt6.QtCore import QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QMenu,
    QSystemTrayIcon,
)

########################################################################
# Configuration
########################################################################

DEVICE = "/dev/input/by-id/usb-Logitech_G502_X_206231615046-event-mouse"

RELEASE_DELAY_MS = 50

SHOW_NOTIFICATION = False

BASE_DIR = Path(__file__).resolve().parent

CONFIG_FILE = BASE_DIR / "ptt_config.json"

DEFAULT_TRIGGER_CODE = ecodes.BTN_EXTRA

ICON_ON = QIcon(str(BASE_DIR / "icons/mic_on.svg"))
ICON_OFF = QIcon(str(BASE_DIR / "icons/mic_off.svg"))

########################################################################
# Fonctions Config
########################################################################


def load_config() -> dict:
    """Charge le fichier de config (bouton + micro)."""

    try:
        return json.loads(CONFIG_FILE.read_text())
    except Exception:
        return {}


def save_config_value(key: str, value):
    """Met à jour une seule clé du fichier de config, en conservant le reste."""

    data = load_config()
    data[key] = value

    try:
        CONFIG_FILE.write_text(json.dumps(data))
    except Exception:
        pass


def load_trigger_code() -> int:
    """Charge le code du bouton déclencheur depuis le fichier de config."""

    try:
        return int(load_config()["trigger_code"])
    except Exception:
        return DEFAULT_TRIGGER_CODE


def save_trigger_code(code: int):
    """Sauvegarde le code du bouton déclencheur."""

    save_config_value("trigger_code", code)


def load_source_name() -> str:
    """Charge le nom de la source micro sélectionnée."""

    return load_config().get("source_name", "@DEFAULT_SOURCE@")


def save_source_name(name: str):
    """Sauvegarde le nom de la source micro sélectionnée."""

    save_config_value("source_name", name)


def list_sources() -> list[tuple[str, str]]:
    """Retourne la liste des sources audio dispo : [(nom, description), ...]."""

    try:
        out = subprocess.check_output(["pactl", "list", "sources"], text=True)
    except Exception:
        return []

    sources = []
    name = None
    description = None

    for line in out.splitlines():

        line = line.strip()

        if line.startswith("Source #"):

            if name is not None:
                sources.append((name, description or name))

            name = None
            description = None

        elif line.startswith("Name:"):
            name = line.split("Name:", 1)[1].strip()

        elif line.startswith("Description:"):
            description = line.split("Description:", 1)[1].strip()

    if name is not None:
        sources.append((name, description or name))

    # On masque les sources "monitor" (retour audio des sorties), pas des micros.
    return [(n, d) for n, d in sources if ".monitor" not in n]


def button_name(code: int) -> str:
    """Retourne un nom lisible pour un code de bouton evdev."""

    name = ecodes.keys.get(code, str(code))

    if isinstance(name, list):
        name = name[0]

    return name


########################################################################
# Fonctions Micro
########################################################################


current_source = load_source_name()


def get_mic_state() -> bool:
    """Retourne True si le micro est actif."""

    try:
        out = subprocess.check_output(
            ["pactl", "get-source-mute", current_source],
            text=True,
        )

        return "no" in out.lower()

    except Exception:
        return False


mic_on = get_mic_state()


def update_icon():

    tray.setIcon(ICON_ON if mic_on else ICON_OFF)
    tray.setToolTip("Micro ON" if mic_on else "Micro OFF")


def set_mic(state: bool):

    global mic_on

    if state == mic_on:
        return

    mic_on = state

    update_icon()

    subprocess.run(
        [
            "pactl",
            "set-source-mute",
            current_source,
            "0" if state else "1",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


    if SHOW_NOTIFICATION:
        tray.showMessage(
            "Push-To-Talk",
            "Micro activé" if state else "Micro coupé",
            QSystemTrayIcon.MessageIcon.Information,
            500,
        )


########################################################################
# Thread lecture souris
########################################################################


class MouseThread(QThread):

    buttonPressed = pyqtSignal()
    buttonReleased = pyqtSignal()
    buttonLearned = pyqtSignal(int)

    def __init__(self, trigger_code: int):
        super().__init__()

        self.running = True
        self.learning = False
        self.paused = False
        self.trigger_code = trigger_code
        self.device = InputDevice(DEVICE)

    def start_learning(self):
        """Passe en mode apprentissage : le prochain bouton pressé sera capturé."""

        self.learning = True

    def set_trigger_code(self, code: int):

        self.trigger_code = code

    def run(self):

        while self.running:

            try:

                for event in self.device.read_loop():

                    if not self.running:
                        return

                    if event.type != ecodes.EV_KEY:
                        continue

                    # Mode apprentissage : capture le prochain bouton pressé,
                    # quel qu'il soit, et ne déclenche pas le PTT avec.
                    if self.learning:

                        if event.value == 1:
                            self.learning = False
                            self.buttonLearned.emit(event.code)

                        continue

                    if event.code != self.trigger_code:
                        continue

                    # En pause : le bouton ne déclenche plus rien.
                    if self.paused:
                        continue

                    if event.value == 1:
                        self.buttonPressed.emit()

                    elif event.value == 0:
                        self.buttonReleased.emit()

            except OSError:
                break

    def stop(self):

        self.running = False

        try:
            self.device.close()
        except Exception:
            pass


########################################################################
# Application
########################################################################

app = QApplication(sys.argv)

tray = QSystemTrayIcon()

trigger_code = load_trigger_code()

menu = QMenu()

set_button_action = menu.addAction(f"Définir bouton (actuel : {button_name(trigger_code)})")

mic_menu = menu.addMenu("Choisir micro")


def refresh_mic_menu():

    mic_menu.clear()

    sources = list_sources()

    if not sources:
        empty_action = mic_menu.addAction("Aucun micro trouvé")
        empty_action.setEnabled(False)
        return

    for name, description in sources:

        action = mic_menu.addAction(description)
        action.setCheckable(True)
        action.setChecked(name == current_source)

        action.triggered.connect(lambda checked, n=name, d=description: select_mic(n, d))


mic_menu.aboutToShow.connect(refresh_mic_menu)

pause_action = menu.addAction("Pause")
pause_action.setCheckable(True)

quit_action = menu.addAction("Quitter")
quit_action.triggered.connect(app.quit)

tray.setContextMenu(menu)

update_icon()
tray.show()

########################################################################
# Timer de relâchement
########################################################################

release_timer = QTimer()
release_timer.setSingleShot(True)
release_timer.timeout.connect(lambda: set_mic(False))

########################################################################
# Thread souris
########################################################################

mouse_thread = MouseThread(trigger_code)

mouse_thread.buttonPressed.connect(release_timer.stop)
mouse_thread.buttonPressed.connect(lambda: set_mic(True))

mouse_thread.buttonReleased.connect(
    lambda: release_timer.start(RELEASE_DELAY_MS)
)


def on_button_learned(code: int):

    mouse_thread.set_trigger_code(code)
    save_trigger_code(code)

    set_button_action.setText(f"Définir bouton (actuel : {button_name(code)})")

    tray.showMessage(
        "Push-To-Talk",
        f"Nouveau bouton assigné : {button_name(code)}",
        QSystemTrayIcon.MessageIcon.Information,
        1500,
    )


def start_button_learning():

    mouse_thread.start_learning()

    tray.showMessage(
        "Push-To-Talk",
        "Appuyez sur le bouton de la souris à assigner...",
        QSystemTrayIcon.MessageIcon.Information,
        3000,
    )


set_button_action.triggered.connect(start_button_learning)
mouse_thread.buttonLearned.connect(on_button_learned)


def select_mic(name: str, description: str):

    global current_source, mic_on

    current_source = name
    save_source_name(name)

    # Resynchronise l'état affiché avec le vrai état de la nouvelle source.
    mic_on = get_mic_state()
    update_icon()

    tray.showMessage(
        "Push-To-Talk",
        f"Micro sélectionné : {description}",
        QSystemTrayIcon.MessageIcon.Information,
        1500,
    )


def on_pause_toggled(checked: bool):

    mouse_thread.paused = checked

    if checked:

        # On coupe un éventuel relâchement en cours et on force le micro ouvert.
        release_timer.stop()
        set_mic(True)

        tray.showMessage(
            "Push-To-Talk",
            "Pause activée : micro ouvert, bouton désactivé",
            QSystemTrayIcon.MessageIcon.Information,
            1500,
        )

    else:

        tray.showMessage(
            "Push-To-Talk",
            "Pause désactivée : bouton réactivé",
            QSystemTrayIcon.MessageIcon.Information,
            1500,
        )


pause_action.toggled.connect(on_pause_toggled)

mouse_thread.start()

########################################################################
# Fermeture propre
########################################################################


def cleanup():

    release_timer.stop()

    mouse_thread.stop()
    mouse_thread.wait(1000)

    # Force le micro à rester ouvert après la fermeture du programme,
    # indépendamment de l'état interne (au cas où il serait désynchronisé).
    subprocess.run(
        ["pactl", "set-source-mute", current_source, "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


app.aboutToQuit.connect(cleanup)

########################################################################

sys.exit(app.exec())
