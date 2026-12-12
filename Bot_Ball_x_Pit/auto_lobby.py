import mmap
import re
import struct
import time
import keyboard

# Сопоставление имён героев (из WrapperDetails/TxtName) с ID их маленькой иконки char_icons_small_X
HERO_ICON_ID_MAP = {
    "Воин": 0,
    "Шароносец": 1,
    "Гуляка": 2,
    "Сокольничий": 3,
    "Радикал": 4,
    "Скряга": 5,
    "Тихоня": 6,
    "Тактик": 7,
    "Копатель": 8,
    "Флагеллант": 9,
    "Слабак": 10,
    "Транжира": 11,
    "Безумный Учёный": 12,
    "Щитоносец": 13,
    "Сизиф": 14,
    "Тень": 15,
    "Опустевшее Гнездо": 16,
    "Встроенный": 17,
    "Кающийся": 18,
    "Мыслитель": 19,
    "Сожители": 20,
    "Беспечный Стрелок": 21,
}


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


def select_weakest_character(bridge: LobbyBridge, excluded_names: set[str] = None) -> tuple[int, str]:
    excluded = set(excluded_names) if excluded_names else set()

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
            if not name or name in excluded:
                continue
            lvl, xp = parse_lvl_xp(cur.get("SEL_LVL", ""), cur.get("SEL_XP", ""))
            candidates.append((lvl, xp, idx, name))

        if not candidates:
            return -1, ""

        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        best_lvl, best_xp, best_idx, best_name = candidates[0]
        print(f"[ЛОББИ] Пробую выбрать героя: {best_name} (Ур. {best_lvl}, XP {best_xp}, слот {best_idx})")

        bridge.send_cmd(1, best_idx, wait_sec=0.18)
        bridge.send_cmd(2, 0, wait_sec=0.40)  # Нажать "Выбрать"

        # Проверяем, не появилось ли окно "Этот герой не может составить пару уже выбранному герою."
        if dismiss_dialog_if_open(bridge):
            print(f"[ЛОББИ] Герой '{best_name}' несовместим с напарником -> исключаю и ищу другого...")
            excluded.add(best_name)
            continue

        return best_idx, best_name


def is_hero_completed(checks_map: dict[int, bool], hero_name: str, fallback_idx: int) -> bool:
    if not checks_map or not hero_name:
        return True
    # Ищем по точному или частичному совпадению имени в словаре иконок
    icon_id = HERO_ICON_ID_MAP.get(hero_name)
    if icon_id is None:
        for k, v in HERO_ICON_ID_MAP.items():
            if k.lower() in hero_name.lower() or hero_name.lower() in k.lower():
                icon_id = v
                break
    if icon_id is not None and icon_id in checks_map:
        return checks_map[icon_id]
    # Запасной вариант по отсортированному списку ID
    sorted_ids = sorted(checks_map.keys())
    if 0 <= fallback_idx < len(sorted_ids):
        return checks_map[sorted_ids[fallback_idx]]
    return True


def set_level_to_mode_index(bridge: LobbyBridge, target_mode_idx: int) -> bool:
    """
    Сбрасывает сложность выбранного уровня на 'Обычно' (индекс 0),
    а затем нажимает вправо ровно target_mode_idx раз.
    Возвращает False, если на этом уровне сложность target_mode_idx ещё не открыта.
    """
    # 1. Сбрасываем влево до 'Обычно'
    while True:
        cur = bridge.read_state()
        if clean_ui_text(cur.get("CUR_MODE", "")) == "Обычно" or cur.get("CAN_PREV_MODE") != "1":
            break
        bridge.send_cmd(8, 0, wait_sec=0.25)

    # 2. Шагаем вправо target_mode_idx раз
    for _ in range(target_mode_idx):
        cur = bridge.read_state()
        if cur.get("CAN_NEXT_MODE") != "1":
            return False
        bridge.send_cmd(6, 0, wait_sec=0.32)

    return True


def scan_levels_in_current_group(bridge: LobbyBridge, idx1: int, name1: str, idx2: int, name2: str) -> bool:
    """
    Сначала проверяет ВСЕ уровни (0..7) на сложности 0 ('Обычно'),
    затем ВСЕ уровни на сложности 1 ('Быстро'), затем на сложности 2 ('Быстро+') и т.д.
    """
    st = bridge.read_state()
    group_name = clean_ui_text(st.get("CUR_GROUP", "Основные уровни"))
    level_count = int(st.get("LEVEL_COUNT", 8))
    print(f"[ЛОББИ] Проверяю вкладку '{group_name}' по сложностям (уровней: {level_count})...")

    for mode_idx in range(12):  # Перебираем сложности: 0='Обычно', 1='Быстро', 2='Быстро+', ...
        any_level_has_this_mode = False
        mode_display_name = ""

        for lvl_idx in range(level_count):
            bridge.send_cmd(5, lvl_idx, wait_sec=0.28)
            cur = bridge.read_state()

            lvl_name = clean_ui_text(cur.get("CUR_LEVEL", ""))
            if cur.get("CAN_PLAY_LVL") != "1" or not lvl_name or "???" in lvl_name:
                continue

            # Выставляем на уровне сложность mode_idx (начиная со сброса на 'Обычно')
            if not set_level_to_mode_index(bridge, mode_idx):
                continue

            any_level_has_this_mode = True
            cur = bridge.read_state()
            if cur.get("SCREEN") != "LEVEL_SELECT":
                return True

            lvl_name = clean_ui_text(cur.get("CUR_LEVEL", f"Уровень {lvl_idx + 1}"))
            cur_mode = clean_ui_text(cur.get("CUR_MODE", "Обычно"))
            mode_display_name = cur_mode

            checks_map = parse_checks_dict(cur.get("CHECKS", ""))
            c1_done = is_hero_completed(checks_map, name1, idx1)
            c2_done = is_hero_completed(checks_map, name2, idx2) if name2 else True

            if not c1_done or not c2_done:
                print(f"[ЛОББИ] Найден непройденный этап: {lvl_name} ({cur_mode}) [{group_name}] -> Запускаю бой!")
                bridge.send_cmd(7, 0, wait_sec=0.65)
                return True

        if not any_level_has_this_mode:
            # Ни на одном уровне эта сложность больше не открыта -> заканчиваем вкладку
            break

        print(f"[ЛОББИ] Все открытые уровни на сложности '{mode_display_name}' пройдены -> перехожу к следующей скорости...")

    return False


def run_lobby_sequence(bridge: LobbyBridge):
    print("\n[ЛОББИ] Обнаружен экран выбора героя (после нажатия 'Играть'). Начинаю подбор...")
    time.sleep(0.35)

    idx1, name1 = select_weakest_character(bridge)
    if idx1 < 0:
        print("[ЛОББИ] Не удалось найти доступных героев.")
        return

    idx2, name2 = -1, ""
    time.sleep(0.30)
    st = bridge.read_state()

    if st.get("SCREEN") == "LOADOUT":
        char2_txt = clean_ui_text(st.get("CHAR2", ""))
        if "Нет партнера" in char2_txt or not char2_txt:
            print("[ЛОББИ] Открыто окно второго героя — выбираю напарника...")
            bridge.send_cmd(3, 0, wait_sec=0.45)
            if bridge.read_state().get("SCREEN") == "CHAR_SELECT":
                idx2, name2 = select_weakest_character(bridge, excluded_names={name1})
                time.sleep(0.30)

        if bridge.read_state().get("SCREEN") == "LOADOUT":
            bridge.send_cmd(4, 0, wait_sec=0.50)

    time.sleep(0.35)
    st = bridge.read_state()
    if st.get("SCREEN") != "LEVEL_SELECT":
        print(f"[ЛОББИ] Ожидался экран уровней, но текущий экран: {st.get('SCREEN')}")
        return

    if scan_levels_in_current_group(bridge, idx1, name1, idx2, name2):
        return

    st = bridge.read_state()
    if st.get("HAS_NG_PLUS") == "1":
        print("[ЛОББИ] Все этапы в 'Основные уровни' пройдены -> переключаюсь на 'Новая игра+'...")
        bridge.send_cmd(9, 0, wait_sec=0.40)
        if scan_levels_in_current_group(bridge, idx1, name1, idx2, name2):
            return

    print("[ЛОББИ] Все открытые уровни и сложности пройдены этими героями -> запускаю текущий выбранный уровень!")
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
