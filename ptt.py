#!/usr/bin/env python3
"""Push-To-Talk : coupe/active le micro tant qu'un bouton de souris est maintenu."""

import json
import logging
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

import pulsectl
from evdev import InputDevice, ecodes
from PyQt6.QtCore import QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

########################################################################
# Configuration
########################################################################

DEVICE = "/dev/input/by-id/usb-Logitech_G502_X_206231615046-event-mouse"
RELEASE_DELAY_MS = 80
SHOW_NOTIFICATION = False

# Vérification périodique de cohérence bouton / micro
WATCHDOG_INTERVAL_MS = 500
# Délai entre deux tentatives de reconnexion de la souris
RECONNECT_DELAY_MS = 2000

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "ptt_config.json"

DEFAULT_TRIGGER_CODE = ecodes.BTN_EXTRA
DEFAULT_SOURCE_NAME = "@DEFAULT_SOURCE@"

ICON_ON_PATH = BASE_DIR / "icons/mic_on.svg"
ICON_OFF_PATH = BASE_DIR / "icons/mic_off.svg"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("ptt")


########################################################################
# Config persistée (bouton + micro)
########################################################################


@dataclass
class Config:
    trigger_code: int = DEFAULT_TRIGGER_CODE
    source_name: str = DEFAULT_SOURCE_NAME

    @classmethod
    def load(cls) -> "Config":
        try:
            data = json.loads(CONFIG_FILE.read_text())
            return cls(
                trigger_code=int(data.get("trigger_code", DEFAULT_TRIGGER_CODE)),
                source_name=str(data.get("source_name", DEFAULT_SOURCE_NAME)),
            )
        except FileNotFoundError:
            return cls()
        except Exception:
            log.exception("Config illisible, valeurs par défaut utilisées")
            return cls()

    def save(self):
        try:
            CONFIG_FILE.write_text(json.dumps(asdict(self)))
        except Exception:
            log.exception("Impossible d'écrire le fichier de config")


def button_name(code: int) -> str:
    """Retourne un nom lisible pour un code de bouton evdev."""
    name = ecodes.keys.get(code, str(code))
    return name[0] if isinstance(name, list) else name


########################################################################
# Contrôle du micro via pulsectl (connexion persistante, pas de subprocess)
########################################################################


class MicController:
    """Encapsule l'état et le contrôle du micro (source PulseAudio/PipeWire active)."""

    def __init__(self, source_name: str):
        self.pulse = pulsectl.Pulse("ptt-app")
        self.source_name = source_name
        self.mic_on = False

    def list_sources(self) -> list[tuple[str, str]]:
        """Retourne [(nom, description), ...], sans les sources 'monitor'."""
        try:
            sources = self.pulse.source_list()
        except pulsectl.PulseError:
            log.exception("Impossible de lister les sources audio")
            return []

        return [
            (s.name, s.description or s.name)
            for s in sources
            if ".monitor" not in s.name
        ]

    def _resolve_source(self, quiet: bool = False):
        """Retourne l'objet PulseSourceInfo courant, ou None si introuvable."""
        try:
            return self.pulse.get_source_by_name(self.source_name)
        except pulsectl.PulseIndexError:
            if not quiet:
                log.warning("Source '%s' introuvable", self.source_name)
            return None
        except pulsectl.PulseError:
            if not quiet:
                log.exception("Erreur pulsectl en résolvant la source")
            return None

    def real_state(self) -> bool | None:
        """Lit l'état RÉEL du micro côté PulseAudio/PipeWire.

        Retourne True si le micro est ouvert, False s'il est coupé,
        None si la source est introuvable.
        """
        src = self._resolve_source(quiet=True)
        if src is None:
            return None
        return not bool(src.mute)

    def force_closed(self):
        """Force le micro à être coupé, sans dépendre de l'état interne connu."""
        src = self._resolve_source()
        if src is None:
            return
        try:
            self.pulse.source_mute(src.index, True)
            self.mic_on = False
        except pulsectl.PulseError:
            log.exception("Impossible de couper le micro")

    def force_open(self):
        """Force le micro à rester ouvert (utilisé à la fermeture du programme)."""
        src = self._resolve_source()
        if src is None:
            return
        try:
            self.pulse.source_mute(src.index, False)
        except pulsectl.PulseError:
            log.exception("Impossible de rouvrir le micro")

    def set(self, state: bool, force: bool = False) -> bool:
        """Met à jour l'état micro si besoin. Retourne True si une action a eu lieu.

        Avec force=True, l'état est appliqué même si le cache indique
        qu'il est déjà correct (utilisé par le watchdog).
        """
        if state == self.mic_on and not force:
            return False

        src = self._resolve_source()
        if src is None:
            return False

        try:
            self.pulse.source_mute(src.index, not state)
        except pulsectl.PulseError:
            log.exception("Impossible de changer l'état du micro")
            return False

        self.mic_on = state
        return True

    def switch_source(self, name: str):
        self.source_name = name
        self.mic_on = False
        self.force_closed()

    def close(self):
        try:
            self.pulse.close()
        except Exception:
            pass


########################################################################
# Thread lecture souris
########################################################################


class MouseThread(QThread):

    buttonPressed = pyqtSignal()
    buttonReleased = pyqtSignal()
    buttonLearned = pyqtSignal(int)
    deviceError = pyqtSignal(str)
    deviceConnected = pyqtSignal()

    def __init__(self, trigger_code: int, device_path: str):
        super().__init__()
        self.running = True
        self.learning = False
        self.paused = False
        self.trigger_code = trigger_code
        self.device_path = device_path
        self.device: InputDevice | None = None

    def start_learning(self):
        """Passe en mode apprentissage : le prochain bouton pressé sera capturé."""
        self.learning = True

    def set_trigger_code(self, code: int):
        self.trigger_code = code

    def is_trigger_held(self) -> bool | None:
        """Lit l'état PHYSIQUE du bouton directement auprès du noyau.

        Retourne True/False, ou None si la souris n'est pas disponible.
        Indépendant des événements reçus : fonctionne même si un
        relâchement a été perdu.
        """
        dev = self.device
        if dev is None:
            return None
        try:
            return self.trigger_code in dev.active_keys()
        except (OSError, AttributeError):
            return None

    def _resync(self):
        """Après une perte d'événements (SYN_DROPPED), réémet l'état réel du bouton."""
        held = self.is_trigger_held()
        log.warning("Événements souris perdus (SYN_DROPPED), resynchronisation : bouton %s",
                    "appuyé" if held else "relâché")
        if held is None or self.paused or self.learning:
            return
        if held:
            self.buttonPressed.emit()
        else:
            self.buttonReleased.emit()

    def _open_device(self) -> bool:
        try:
            self.device = InputDevice(self.device_path)
            return True
        except (FileNotFoundError, OSError):
            self.device = None
            return False

    def run(self):
        error_reported = False

        while self.running:
            # --- (Re)connexion ---
            if self.device is None:
                if not self._open_device():
                    if not error_reported:
                        msg = f"Souris introuvable ({self.device_path}), nouvelle tentative en cours..."
                        log.error(msg)
                        self.deviceError.emit(msg)
                        error_reported = True
                    self.msleep(RECONNECT_DELAY_MS)
                    continue

                log.info("Souris connectée : %s", self.device.name)
                if error_reported:
                    self.deviceConnected.emit()
                error_reported = False

            # --- Lecture des événements ---
            try:
                for event in self.device.read_loop():

                    if not self.running:
                        return

                    if event.type == ecodes.EV_SYN and event.code == ecodes.SYN_DROPPED:
                        self._resync()
                        continue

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

            except OSError as exc:
                if not self.running:
                    return
                log.error("Erreur de lecture du périphérique souris : %s", exc)
                self.deviceError.emit(f"Souris déconnectée ({exc}), reconnexion...")
                error_reported = True
                # Le relâchement ne viendra jamais : on le simule.
                self.buttonReleased.emit()
                try:
                    self.device.close()
                except Exception:
                    pass
                self.device = None
                self.msleep(RECONNECT_DELAY_MS)

    def stop(self):
        self.running = False
        if self.device is not None:
            try:
                self.device.close()
            except Exception:
                pass


########################################################################
# Application
########################################################################


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    config = Config.load()

    if not Path(DEVICE).exists():
        log.warning(
            "Le périphérique %s n'existe pas encore (souris débranchée ?). "
            "L'app démarre quand même et réessaiera de s'y connecter.",
            DEVICE,
        )

    icon_on = QIcon(str(ICON_ON_PATH)) if ICON_ON_PATH.exists() else QIcon.fromTheme("microphone")
    icon_off = QIcon(str(ICON_OFF_PATH)) if ICON_OFF_PATH.exists() else QIcon.fromTheme("microphone-sensitivity-muted")

    mic = MicController(config.source_name)
    mic.force_closed()

    tray = QSystemTrayIcon()

    def update_icon():
        tray.setIcon(icon_on if mic.mic_on else icon_off)
        tray.setToolTip("Micro ON" if mic.mic_on else "Micro OFF")

    def notify(title: str, msg: str, ms: int = 1500):
        if SHOW_NOTIFICATION:
            tray.showMessage(title, msg, QSystemTrayIcon.MessageIcon.Information, ms)

    def set_mic(state: bool):
        if mic.set(state):
            update_icon()
            notify("Push-To-Talk", "Micro activé" if state else "Micro coupé", 500)

    update_icon()
    tray.show()

    # --- Menu ---
    menu = QMenu()

    set_button_action = menu.addAction(
        f"Définir bouton (actuel : {button_name(config.trigger_code)})"
    )

    mic_menu = menu.addMenu("Choisir micro")

    def select_mic(name: str, description: str):
        mic.switch_source(name)
        config.source_name = name
        config.save()
        update_icon()
        notify("Push-To-Talk", f"Micro sélectionné : {description}")

    def refresh_mic_menu():
        mic_menu.clear()
        sources = mic.list_sources()

        if not sources:
            empty_action = mic_menu.addAction("Aucun micro trouvé")
            empty_action.setEnabled(False)
            return

        for name, description in sources:
            action = mic_menu.addAction(description)
            action.setCheckable(True)
            action.setChecked(name == mic.source_name)
            action.triggered.connect(
                lambda checked, n=name, d=description: select_mic(n, d)
            )

    mic_menu.aboutToShow.connect(refresh_mic_menu)

    pause_action = menu.addAction("Pause")
    pause_action.setCheckable(True)

    quit_action = menu.addAction("Quitter")
    quit_action.triggered.connect(app.quit)

    tray.setContextMenu(menu)

    # --- Timer de relâchement ---
    release_timer = QTimer()
    release_timer.setSingleShot(True)
    release_timer.timeout.connect(lambda: set_mic(False))

    # --- Thread souris ---
    mouse_thread = MouseThread(config.trigger_code, DEVICE)

    mouse_thread.buttonPressed.connect(release_timer.stop)
    mouse_thread.buttonPressed.connect(lambda: set_mic(True))
    mouse_thread.buttonReleased.connect(lambda: release_timer.start(RELEASE_DELAY_MS))

    def on_device_error(msg: str):
        tray.showMessage(
            "Push-To-Talk",
            msg,
            QSystemTrayIcon.MessageIcon.Critical,
            3000,
        )

    mouse_thread.deviceError.connect(on_device_error)
    mouse_thread.deviceConnected.connect(
        lambda: notify("Push-To-Talk", "Souris reconnectée")
    )

    def on_button_learned(code: int):
        mouse_thread.set_trigger_code(code)
        config.trigger_code = code
        config.save()

        set_button_action.setText(f"Définir bouton (actuel : {button_name(code)})")
        notify("Push-To-Talk", f"Nouveau bouton assigné : {button_name(code)}")

    def start_button_learning():
        mouse_thread.start_learning()
        notify(
            "Push-To-Talk",
            "Appuyez sur le bouton de la souris à assigner...",
            3000,
        )

    set_button_action.triggered.connect(start_button_learning)
    mouse_thread.buttonLearned.connect(on_button_learned)

    def on_pause_toggled(checked: bool):
        mouse_thread.paused = checked
        release_timer.stop()

        if checked:
            # Pause : micro ouvert en permanence, bouton désactivé.
            set_mic(True)
            notify("Push-To-Talk", "Pause activée : micro ouvert, bouton désactivé")
        else:
            # Sortie de pause : on revient à l'état réel du bouton
            # (avant, le micro restait ouvert jusqu'au prochain appui).
            set_mic(bool(mouse_thread.is_trigger_held()))
            notify("Push-To-Talk", "Pause désactivée : bouton réactivé")

    pause_action.toggled.connect(on_pause_toggled)

    # --- Watchdog : vérifie périodiquement bouton physique vs micro réel ---
    def watchdog():
        if mouse_thread.paused:
            desired = True
        else:
            held = mouse_thread.is_trigger_held()
            if mouse_thread.learning or held is None:
                held = False
            # Pendant le délai de relâchement, le micro doit encore être ouvert.
            desired = held or release_timer.isActive()

        real = mic.real_state()
        if real is None:
            return  # source introuvable, rien à faire

        if real != desired or mic.mic_on != desired:
            log.warning(
                "Incohérence détectée (micro réel=%s, cache=%s, attendu=%s) : correction",
                "ON" if real else "OFF",
                "ON" if mic.mic_on else "OFF",
                "ON" if desired else "OFF",
            )
            if not desired:
                release_timer.stop()
            mic.set(desired, force=True)
            update_icon()

    watchdog_timer = QTimer()
    watchdog_timer.timeout.connect(watchdog)
    watchdog_timer.start(WATCHDOG_INTERVAL_MS)

    mouse_thread.start()

    # --- Fermeture propre ---
    def cleanup():
        watchdog_timer.stop()
        release_timer.stop()
        mouse_thread.stop()
        mouse_thread.wait(1000)

        # Force le micro à rester ouvert après la fermeture du programme,
        # indépendamment de l'état interne (au cas où il serait désynchronisé).
        mic.force_open()
        mic.close()

    app.aboutToQuit.connect(cleanup)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
