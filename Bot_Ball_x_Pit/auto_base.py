import ctypes
from ctypes import wintypes
import mmap
import struct
import time
import keyboard

CMD_STRUCT = struct.Struct("<iii")
user32 = ctypes.windll.user32

def move_cursor_to_right_edge():
    """Уводит курсор мыши в правую пустую часть окна игры, чтобы он не наводился на список ярусов."""
    hwnd = user32.FindWindowW(None, "BALL x PIT")
    if not hwnd:
        hwnd = user32.FindWindowW(None, "Balls")
    if not hwnd:
        hwnd = user32.GetForegroundWindow()

    rect = wintypes.RECT()
    pt = wintypes.POINT(0, 0)
    if hwnd and user32.GetClientRect(hwnd, ctypes.byref(rect)) and user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w > 200 and h > 200:
            user32.SetCursorPos(pt.x + int(w * 0.94), pt.y + int(h * 0.50))
            return

    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    user32.SetCursorPos(int(sw * 0.94), int(sh * 0.50))

class BaseBridge:
    def __init__(self):
        self.mmf = mmap.mmap(-1, 2048, tagname="BallXPitBotMem")
        self.cmd_id = int(time.time() % 100000) * 10 + 500000

    def read_state(self) -> dict[str, str]:
        try:
            self.mmf.seek(640)
            length = struct.unpack("<i", self.mmf.read(4))[0]
            if 0 < length <= 1380:
                text = self.mmf.read(length).decode("utf-8", errors="ignore")
                res = {}
                for line in text.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        res[k.strip()] = v.strip()
                return res
        except Exception:
            pass
        return {}

    def send_cmd(self, cmd_type: int, arg1: int = 0, wait_sec: float = 0.40):
        self.cmd_id += 1
        self.mmf.seek(600)
        self.mmf.write(CMD_STRUCT.pack(self.cmd_id, cmd_type, arg1))
        time.sleep(wait_sec)

def main():
    print("=== АВТО-БАЗА BALL x PIT ЗАПУЩЕНА ===")
    print("  Автоматически закрывает окно ресурсов и нажимает 'Играть' на базе...")
    print("  F7 — Выход из скрипта auto_base.py\n")

    bridge = BaseBridge()
    was_on_base = False

    while True:
        if keyboard.is_pressed("f7"):
            print("\n[БАЗА] Нажата F7 — выход из скрипта.")
            break

        st = bridge.read_state()
        screen = st.get("SCREEN", "NONE")

        if screen == "BASE":
            if not was_on_base:
                was_on_base = True
                print("[БАЗА] Обнаружена база! Жду завершения анимации возвращения (5.5 сек)...")
                time.sleep(5.5)

            st = bridge.read_state()
            if st.get("HAS_OFFLINE_OK") == "1":
                print("[БАЗА] Закрываю окно ресурсов ('Хорошо')...")
                bridge.send_cmd(12, 0, wait_sec=0.80)
                continue

            if st.get("SCREEN") == "BASE":
                print("[БАЗА] Нажимаю кнопку 'Играть' и увожу курсор вправо -> передаю управление в auto_lobby.py...")
                bridge.send_cmd(13, 0, wait_sec=0.20)
                move_cursor_to_right_edge()
                time.sleep(0.80)
        else:
            was_on_base = False

        time.sleep(0.35)

if __name__ == "__main__":
    main()
