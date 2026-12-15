import mmap
import re
import struct
import time
import keyboard

# Точная карта слотов CHAR_SELECT (0..21) -> ID иконки char_icons_small_X (проверено по логам)
SLOT_TO_ICON_ID = [
    0,   # 0: Воин (Y=-59.5, X=42.8)
    2,   # 1: Беспечный Стрелок (Y=-59.5, X=43.0)
    10,  # 2: Тихие Соседи (Y=-59.5, X=43.1)
    3,   # 3: Мыслитель (Y=-59.5, X=43.3)
    1,   # 4: Кающаяся (Y=-59.5, X=43.4)
    6,   # 5: Ветеран (Y=-59.5, X=43.6)
    8,   # 6: Покинутая Мать (Y=-59.5, X=43.8)
    9,   # 7: Тень (Y=-59.5, X=43.9)
    13,  # 8: Местный Сизиф (Y=-59.6, X=42.8)
    12,  # 9: Щитоносец (Y=-59.6, X=43.0)
    11,  # 10: Физик (Y=-59.6, X=43.1)
    5,   # 11: Транжира (Y=-59.6, X=43.3)
    15,  # 12: Жонглер (Y=-59.6, X=43.4)
    14,  # 13: Флагеллант (Y=-59.6, X=43.6)
    16,  # 14: Проходчик (Y=-59.6, X=43.8)
    4,   # 15: Тактик (Y=-59.6, X=43.9)
    17,  # 16: Тихоня (Y=-59.7, X=42.8)
    21,  # 17: Барахольщик (Y=-59.7, X=43.0)
    7,   # 18: Радикал (Y=-59.7, X=43.1)
    18,  # 19: Сокольничая (Y=-59.7, X=43.3)
    20,  # 20: Кутила (Y=-59.7, X=43.4)
    19,  # 21: Шароносец (Y=-59.7, X=43.6)
]

class LobbyBridge:
    def __init__(self, mem_name="BallXPitBotMem", size=2048):
        self.mm = mmap.mmap(-1, size, tagname=mem_name)
        self.cmd_seq = int(time.time()) % 100000

    def read_state(self) -> dict:
        state_code = struct.unpack_from("<f", self.mm, 0)[0]
        str_len = struct.unpack_from("<i", self.mm, 640)[0]
        res = {"state_code": int(state_code), "SCREEN": "NONE", "ACK_CMD": "0"}
        if 0 < str_len <= 1380:
            raw_bytes = self.mm[644 : 644 + str_len]
            text = raw_bytes.decode("utf-8", errors="ignore")
            for line in text.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    res[k.strip()] = v.strip()
        return res

    def send_cmd(self, cmd_type: int, arg1: int = 0, wait_sec: float = 0.25):
        self.cmd_seq += 1
        struct.pack_into("<iii", self.mm, 600, self.cmd_seq, cmd_type, arg1)
        deadline = time.time() + 1.5
        while time.time() < deadline:
            st = self.read_state()
            if int(st.get("ACK_CMD", 0)) == self.cmd_seq:
                break
            time.sleep(0.03)
        time.sleep(wait_sec)


def clean_ui_text(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_lvl_xp(lvl_str: str, xp_str: str) -> tuple[int, int]:
    lvl_m = re.search(r"(\d+)", lvl_str)
    lvl = int(lvl_m.group(1)) if lvl_m else 999
    xp_m = re.search(r"(\d+)", xp_str.replace(" ", "").replace("\xa0", ""))
    xp = int(xp_m.group(1)) if xp_m else 999999999
    return lvl, xp


def parse_checks_dict(checks_str: str) -> dict[int, bool]:
    """Возвращает словарь {icon_id: has_check} из строки вида 'char_icons_small_0:1,char_icons_small_2:0,...'"""
    result = {}
    if not checks_str:
        return result
    for item in checks_str.split(","):
        if ":" in item:
            icon, flag = item.split(":", 1)
            m = re.search(r"(\d+)$", icon.strip())
            if m:
                result[int(m.group(1))] = (flag.strip() == "1")
    return result


def dismiss_dialog_if_open(bridge: LobbyBridge) -> bool:
    """Если открылось окно 'Этот герой не может составить пару...' — нажимает 'Хорошо' и возвращает True."""
    st = bridge.read_state()
    if st.get("HAS_DIALOG_OK") == "1":
        bridge.send_cmd(10, 0, wait_sec=0.30)
        return True
    return False


def extract_sprite_id(sprite_name: str) -> int | None:
    if not sprite_name:
        return None
    m = re.search(r"(\d+)$", sprite_name.strip())
    return int(m.group(1)) if m else None


_GLOBAL_NAME_TO_SLOT: dict[str, int] = {}

def select_weakest_character(bridge: LobbyBridge, excluded_ids: set[int | str] = None) -> tuple[int, str, int | None]:
    excluded = set(excluded_ids) if excluded_ids else set()

    while True:
        dismiss_dialog_if_open(bridge)
        st = bridge.read_state()
        char_count = int(st.get("CHAR_COUNT", 0))
        candidates = []

        for idx in range(char_count):
            bridge.send_cmd(1, idx, wait_sec=0.14)
            cur = bridge.read_state()
            if cur.get("CAN_SELECT") != "1":
                continue
            name = clean_ui_text(cur.get("SEL_NAME", ""))
            if not name:
                continue
            if char_count >= 22:
                _GLOBAL_NAME_TO_SLOT[name] = idx
            if name in excluded:
                continue
            lvl, xp = parse_lvl_xp(cur.get("SEL_LVL", ""), cur.get("SEL_XP", ""))
            real_slot = _GLOBAL_NAME_TO_SLOT.get(name, idx)
            candidates.append((lvl, xp, idx, name, real_slot))

        if not candidates:
            return -1, "", None

        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        best_lvl, best_xp, best_idx, best_name, best_real_slot = candidates[0]
        print(f"[ЛОББИ] Пробую выбрать героя: {best_name} (Ур. {best_lvl}, XP {best_xp}, слот {best_real_slot})")

        bridge.send_cmd(1, best_idx, wait_sec=0.18)
        bridge.send_cmd(2, 0, wait_sec=0.40)

        if dismiss_dialog_if_open(bridge):
            print(f"[ЛОББИ] Герой '{best_name}' несовместим с напарником -> исключаю и ищу другого...")
            excluded.add(best_name)
            continue

        return best_real_slot, best_name, None


def is_hero_completed(checks_map: dict[int, bool], hero_name: str, slot_idx: int, sprite_id: int | None = None) -> bool:
    if not checks_map or slot_idx < 0:
        return True
    if 0 <= slot_idx < len(SLOT_TO_ICON_ID):
        icon_id = SLOT_TO_ICON_ID[slot_idx]
        if icon_id in checks_map:
            return checks_map[icon_id]
    return True

def set_level_to_mode_index(bridge: LobbyBridge, target_mode_idx: int) -> bool:
    # 1. Сбрасываем влево до самой первой сложности
    for _ in range(15):
        cur = bridge.read_state()
        if cur.get("CAN_PREV_MODE") != "1":
            break
        bridge.send_cmd(8, 0, wait_sec=0.25)

    # 2. Шагаем вправо ровно target_mode_idx раз
    for _ in range(target_mode_idx):
        cur = bridge.read_state()
        if cur.get("CAN_NEXT_MODE") != "1":
            return False
        prev_mode = cur.get("CUR_MODE", "")
        bridge.send_cmd(6, 0, wait_sec=0.32)
        if bridge.read_state().get("CUR_MODE", "") == prev_mode:
            return False

    return True

def scan_levels_in_current_group(
    bridge: LobbyBridge,
    idx1: int, name1: str, spr1: int | None,
    idx2: int, name2: str, spr2: int | None,
) -> bool:
    st = bridge.read_state()
    group_name = clean_ui_text(st.get("CUR_GROUP", "Main Stages"))
    level_count = int(st.get("LEVEL_COUNT", 8))
    print(f"[ЛОББИ] Проверяю вкладку '{group_name}' по сложностям (уровней: {level_count})...")

    for mode_idx in range(12):
        any_level_has_this_mode = False
        mode_display_name = ""

        for lvl_idx in range(level_count):
            bridge.send_cmd(5, lvl_idx, wait_sec=0.28)
            cur = bridge.read_state()

            lvl_name = clean_ui_text(cur.get("CUR_LEVEL", ""))
            if cur.get("CAN_PLAY_LVL") != "1" or not lvl_name or "???" in lvl_name:
                continue

            if not set_level_to_mode_index(bridge, mode_idx):
                continue

            any_level_has_this_mode = True

            checks_map = {}
            for _ in range(8):
                cur = bridge.read_state()
                if cur.get("SCREEN") != "LEVEL_SELECT":
                    return True
                checks_map = parse_checks_dict(cur.get("CHECKS", ""))
                if len(checks_map) >= 20:
                    break
                time.sleep(0.10)

            lvl_name = clean_ui_text(cur.get("CUR_LEVEL", f"Level {lvl_idx + 1}"))
            cur_mode = clean_ui_text(cur.get("CUR_MODE", f"Mode {mode_idx}"))
            mode_display_name = cur_mode

            c1_done = is_hero_completed(checks_map, name1, idx1, spr1)
            c2_done = is_hero_completed(checks_map, name2, idx2, spr2) if (idx2 >= 0) else True

            print(f"[ЛОББИ] Проверка: {lvl_name} ({cur_mode}) | {name1}={'OK' if c1_done else 'НЕТ'}, {name2}={'OK' if c2_done else 'НЕТ'}")

            if not c1_done or not c2_done:
                print(f"[ЛОББИ] Найден непройденный этап: {lvl_name} ({cur_mode}) [{group_name}] -> Запускаю бой!")
                bridge.send_cmd(7, 0, wait_sec=0.65)
                if bridge.read_state().get("HAS_CONFIRM_DIALOG") == "1":
                    print("[ЛОББИ] Ярус уже пройден -> жму 'Нет' и ищу дальше...")
                    bridge.send_cmd(11, 0, wait_sec=0.45)
                    continue
                return True

        if not any_level_has_this_mode:
            break

        print(f"[ЛОББИ] Все открытые уровни на сложности '{mode_display_name}' пройдены -> следующая скорость...")

    return False


def run_lobby_sequence(bridge: LobbyBridge):
    print("\n[ЛОББИ] Обнаружен экран выбора героя. Начинаю подбор...")
    time.sleep(0.35)

    idx1, name1, spr1 = select_weakest_character(bridge)
    if idx1 < 0:
        print("[ЛОББИ] Не удалось найти доступных героев.")
        return

    idx2, name2, spr2 = -1, "", None
    time.sleep(0.30)
    st = bridge.read_state()

    if st.get("SCREEN") == "LOADOUT":
        if st.get("HAS_PARTNER") != "1":
            print("[ЛОББИ] Открыто окно второго героя — выбираю напарника...")
            bridge.send_cmd(3, 0, wait_sec=0.45)
            if bridge.read_state().get("SCREEN") == "CHAR_SELECT":
                ex_key = spr1 if spr1 is not None else name1
                idx2, name2, spr2 = select_weakest_character(bridge, excluded_ids={ex_key})
                time.sleep(0.30)

        if bridge.read_state().get("SCREEN") == "LOADOUT":
            bridge.send_cmd(4, 0, wait_sec=0.50)

    time.sleep(0.35)
    st = bridge.read_state()
    if st.get("SCREEN") != "LEVEL_SELECT":
        print(f"[ЛОББИ] Ожидался экран уровней, но текущий экран: {st.get('SCREEN')}")
        return

    if scan_levels_in_current_group(bridge, idx1, name1, spr1, idx2, name2, spr2):
        return

    st = bridge.read_state()
    if st.get("HAS_NG_PLUS") == "1":
        print("[ЛОББИ] Все этапы пройдены -> переключаюсь на 'Новая игра+'...")
        bridge.send_cmd(9, 0, wait_sec=0.40)
        if scan_levels_in_current_group(bridge, idx1, name1, spr1, idx2, name2, spr2):
            return

    print("[ЛОББИ] Все открытые уровни и сложности пройдены -> запускаю текущий выбранный уровень!")
    bridge.send_cmd(7, 0, wait_sec=0.60)

def main():
    print("=== АВТО-ЛОББИ BALL x PIT ЗАПУЩЕНО ===")
    print("  Ожидание нажатия кнопки 'Играть' на базе...")
    print("  F8 — Выход из скрипта auto_lobby.py\n")

    bridge = LobbyBridge()
    already_handled_lobby = False

    while True:
        if keyboard.is_pressed("f8"):
            print("[ЛОББИ] Остановка по клавише F8.")
            break

        st = bridge.read_state()
        screen = st.get("SCREEN", "NONE")
        state_code = st.get("state_code", 3)

        if state_code == 3 and screen == "CHAR_SELECT" and not already_handled_lobby:
            already_handled_lobby = True
            run_lobby_sequence(bridge)
        elif state_code == 0 or (state_code == 3 and screen == "NONE"):
            # Когда бой начался или окно закрыто обратно на базу — сбрасываем флаг для следующего забега
            already_handled_lobby = False

        time.sleep(0.15)


if __name__ == "__main__":
    main()
