import time
import math
import mmap
import ctypes
import struct
import ctypes
from ctypes import wintypes
import numpy as np
import pydirectinput
import keyboard
import os
import json
import hashlib
from pynput import mouse, keyboard as pynput_kb
import gymnasium as gym
from gymnasium import spaces

pydirectinput.PAUSE = 0
pydirectinput.FAILSAFE = False

TIME_SCALE = 1.0

user32 = ctypes.windll.user32

# Бинарный протокол Shared Memory: 30 float от C# (включая bestAimVx, bestAimVy), 6 float от Python
STATE_STRUCT = struct.Struct('<30f')
CMD_STRUCT = struct.Struct('<6f')

def hash_card_name(name: str) -> float:
    """Переводит строковое название карты/эволюции/ресурса в стабильное число в диапазоне [-1.0 .. 1.0]."""
    if not name:
        return 0.0
    clean = name.replace("[sel]", "").strip()
    if not clean:
        return 0.0
    digest = hashlib.md5(clean.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "little")
    return (val / 2147483647.5) - 1.0

def click_right_mouse_button():
    """Нажимает и отпускает правую кнопку мыши через Windows API (отзыв шаров у Тактика)."""
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    ctypes.windll.user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    ctypes.windll.user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
    
def get_game_client_rect():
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
            return pt.x, pt.y, w, h

    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


class BallXPitEnv(gym.Env):
    def __init__(self):
        super(BallXPitEnv, self).__init__()
        
        # Непрерывное векторное управление (4 числа в диапазоне [-1.0 .. 1.0]):
        # [0] move_x, [1] move_y, [2] aim_x, [3] aim_y, [4] card_choice, [5] menu_special
        self.action_space = spaces.Box(low=-1.0, high=1.0, shape=(6,), dtype=np.float32)
        self.observation_space = spaces.Box(low=-1.5, high=1.5, shape=(38,), dtype=np.float32)

        self.mmf = mmap.mmap(-1, 2048, tagname="BallXPitBotMem")
        self.raw_data = np.zeros(30, dtype=np.float32)

        self.episode_picked_cards = {}
        self.episode_net_reward = 0.0
        self.last_seen_picked_name = ""
        
        self.last_hp = 100.0
        self.last_xp = 0.0
        self.last_enemy_count = 0
        self.last_pickup_count = 0
        self.last_gem_dist = None
        self.in_menu = False
        self.on_base = False
        self.steps_in_menu = 0
        self.max_steps_in_menu = 120
        self.survival_steps = 0
        self.revive_grace_ticks = 0
        self.aim_tick = 0
        self.last_aim_vec = (0.0, 1.0)
        self.last_frozen_state = None
        self.frozen_ticks = 0
        self.tactician_move_start = None
        self.tactician_has_shot = False
        self.on_return_to_base_callback = None

        self.smooth_move_x = 0.0
        self.smooth_move_y = 0.0
        self.prev_move_x = 0.0
        self.prev_move_y = 0.0

        self.last_damage_time = time.time()
        self.last_damage_dealt_time = time.time()
        self.last_recall_time = time.time()
        self.next_card_choose_time = 0.0
        self.last_click_time = 0.0

        self.human_mode = False
        self.bot_acting = False
        self.last_human_input_time = 0.0
        self.human_timeout = 2.0
        self.last_click = None

        self.mouse_listener = mouse.Listener(on_click=self._on_mouse_click)
        self.mouse_listener.start()
        self.kb_listener = pynput_kb.Listener(on_press=self._on_key_press)
        self.kb_listener.start()
        
        self.RESOURCE_CARDS = {
            "icon_gold_bag",
            "icon_wheat_pile",
            "icon_wood_pile",
            "icon_stone_pile",
        }
        self.resource_picks_file = "models/resource_picks.json"
        self.resource_picks = self._load_resource_picks()
        
    def _is_resource_card(self, card_id: str) -> bool:
        if not card_id:
            return False
        clean = card_id.replace("evo:", "").replace("combo:", "").replace("[sel]", "").strip()
        return clean in self.RESOURCE_CARDS or any(res in clean for res in self.RESOURCE_CARDS)

    def _load_resource_picks(self) -> dict[str, int]:
        if os.path.exists(self.resource_picks_file):
            try:
                with open(self.resource_picks_file, "r", encoding="utf-8") as f:
                    return {k: int(v) for k, v in json.load(f).items()}
            except Exception:
                pass
        return {}

    def _save_resource_picks(self):
        try:
            os.makedirs(os.path.dirname(self.resource_picks_file), exist_ok=True)
            with open(self.resource_picks_file, "w", encoding="utf-8") as f:
                json.dump(self.resource_picks, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _record_resource_pick(self, res_id: str):
        clean = res_id.replace("[sel]", "").strip()
        self.resource_picks[clean] = self.resource_picks.get(clean, 0) + 1
        # Сдвигаем все счётчики вниз к 1, если минимальный >= 2
        if len(self.resource_picks) >= len(self.RESOURCE_CARDS):
            min_p = min(self.resource_picks.values())
            if min_p >= 2:
                shift = min_p - 1
                for k in self.resource_picks:
                    self.resource_picks[k] = max(1, self.resource_picks[k] - shift)
        self._save_resource_picks()

    def _to_screen(self, rel_x: float, rel_y: float):
        # Запрет на клики в правый верхний угол (кнопки скорости 1/4, 1/2, >, >>, >>>)
        if rel_x > 0.77 and rel_y < 0.09:
            rel_x = 0.50
            rel_y = 0.30
        left, top, w, h = get_game_client_rect()
        return left + int(w * rel_x), top + int(h * rel_y)

    def _trigger_human_mode(self):
        self.last_human_input_time = time.time()
        if not self.human_mode:
            self.human_mode = True
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
            print("\n[ПОДСКАЗКА ПОЛЬЗОВАТЕЛЯ: ВКЛ] Управление у вас! Игра на скорости 1.0x...")

    def _on_mouse_move(self, x, y):
        if not self.bot_acting:
            self._trigger_human_mode()

    def _on_mouse_click(self, x, y, button, pressed):
        if self.bot_acting or self.on_base:
            return
        if pressed and button == mouse.Button.left:
            self._trigger_human_mode()
            self.last_click = (x, y)

    def _on_key_press(self, key):
        if self.bot_acting or self.in_menu or self.on_base:
            return
        try:
            if hasattr(key, 'char') and key.char is not None:
                if key.char.lower() in ('w', 'a', 's', 'd', 'ц', 'ф', 'ы', 'в'):
                    self._trigger_human_mode()
        except Exception:
            pass
        if key in (pynput_kb.Key.up, pynput_kb.Key.down, pynput_kb.Key.left, pynput_kb.Key.right):
            self._trigger_human_mode()

    def _update_human_mode_state(self):
        if self.human_mode:
            if (keyboard.is_pressed('w') or keyboard.is_pressed('a') or 
                keyboard.is_pressed('s') or keyboard.is_pressed('d') or
                keyboard.is_pressed('up') or keyboard.is_pressed('down') or 
                keyboard.is_pressed('left') or keyboard.is_pressed('right')):
                self.last_human_input_time = time.time()

            if time.time() - self.last_human_input_time > self.human_timeout:
                self.human_mode = False
                self.last_click = None
                print(f"\n[ПОДСКАЗКА ПОЛЬЗОВАТЕЛЯ: ВЫКЛ] Управление возвращено боту (скорость {TIME_SCALE}x)!")

    def _get_human_action(self):
        left_k = keyboard.is_pressed('a') or keyboard.is_pressed('left')
        right_k = keyboard.is_pressed('d') or keyboard.is_pressed('right')
        up_k = keyboard.is_pressed('w') or keyboard.is_pressed('up')
        down_k = keyboard.is_pressed('s') or keyboard.is_pressed('down')

        move_x = (-1.0 if left_k else 0.0) + (1.0 if right_k else 0.0)
        move_y = (-1.0 if down_k else 0.0) + (1.0 if up_k else 0.0)
        m_len = math.hypot(move_x, move_y)
        if m_len > 1.0:
            move_x /= m_len
            move_y /= m_len

        aim_x = float(np.clip(self.raw_data.item(28) / 7.2, -1.0, 1.0))
        aim_y = float(np.clip(self.raw_data.item(29) / 10.0, -1.0, 1.0))
        card_choice = 0.0
        menu_special = 0.0
        has_menu_click = False

        if int(self.raw_data.item(0)) == 1:
            _, menu_flags, card_options = self._read_cards_from_plugin()
            if "[manual:reroll]" in menu_flags:
                menu_special = 0.85
                has_menu_click = True
                print(f"[УЧИТЕЛЬ | МЕНЮ] Ваш выбор: Бесплатный переброс (menu_special={menu_special:+.2f})")
            elif "[manual:banish]" in menu_flags:
                menu_special = -0.85
                has_menu_click = True
                print(f"[УЧИТЕЛЬ | МЕНЮ] Ваш выбор: Сбросить / Исключить карту (menu_special={menu_special:+.2f})")

        if self.last_click is not None:
            cx, cy = self.last_click
            self.last_click = None
            left, top, w, h = get_game_client_rect()
            rel_x = (cx - left) / max(w, 1)
            rel_y = (cy - top) / max(h, 1)

            if int(self.raw_data.item(0)) == 1:
                if not has_menu_click:
                    _, menu_flags, card_options = self._read_cards_from_plugin()
                    num_opts = len(card_options)
                    # Карточки/эволюции расположены по горизонтали в центральной зоне [0.22 .. 0.78]
                    if num_opts > 0 and 0.22 <= rel_x <= 0.78 and 0.20 <= rel_y <= 0.85:
                        norm_x = (rel_x - 0.22) / 0.56
                        slot_idx = min(max(int(norm_x * num_opts), 0), num_opts - 1)
                        card_choice = ((slot_idx + 0.5) / num_opts) * 2.0 - 1.0
                        menu_special = 0.0
                        has_menu_click = True
                        action_label = "Исключение карты" if "[banish_active]" in menu_flags else "Выбор карты"
                        print(f"[УЧИТЕЛЬ | МЕНЮ] {action_label}: {card_options[slot_idx]} (слот {slot_idx}/{num_opts - 1}, цель={card_choice:+.2f})")
            else:
                # Переводим экранный клик в нормированные координаты боевой ямы [-1.0 .. 1.0]
                world_x = (rel_x - 0.500) / (0.195 / 7.1)
                world_y = 8.8 - ((rel_y - 0.060) / (0.790 / 18.6))
                py = float(self.raw_data.item(6))
                min_world_y = float(np.clip(py + 0.5, -8.8, 9.2))
                aim_x = float(np.clip(world_x / 7.1, -1.0, 1.0))
                aim_y = float(np.clip(max(world_y, min_world_y) / 9.3, -1.0, 1.0))

        self._last_human_menu_click = has_menu_click
        return np.array([move_x, move_y, aim_x, aim_y, card_choice, menu_special], dtype=np.float32)

    def _send_to_plugin(self, active: bool, move_x: float, move_y: float, time_scale: float, ui_btn: int = -1):
        ts = float(time.monotonic() % 10000.0) + 1.0
        packed = CMD_STRUCT.pack(
            ts,
            1.0 if active else 0.0,
            float(move_x),
            float(move_y),
            float(time_scale),
            float(ui_btn)
        )
        self.mmf.seek(512)
        self.mmf.write(packed)

    def _read_raw_from_plugin(self):
        try:
            self.mmf.seek(0)
            buf = self.mmf.read(STATE_STRUCT.size)
            if len(buf) == STATE_STRUCT.size:
                vals = STATE_STRUCT.unpack(buf)
                self.raw_data = np.asarray(vals, dtype=np.float32)
        except Exception:
            pass
        return self.raw_data.copy()
        
    def _read_cards_from_plugin(self):
        try:
            self.mmf.seek(128)
            raw_bytes = self.mmf.read(360)
            length = struct.unpack('<H', raw_bytes[:2])[0]
            if 0 < length <= 358:
                text = raw_bytes[2:2 + length].decode('utf-8', errors='ignore')
                parts = text.split('|')
                picked = parts[0].replace('picked:', '', 1) if len(parts) > 0 else ""
                flags = parts[1].replace('flags:', '', 1) if len(parts) > 1 and parts[1].startswith('flags:') else ""
                start_idx = 2 if (len(parts) > 1 and parts[1].startswith('flags:')) else 1
                options = [p for p in parts[start_idx:] if p]
                return picked, flags, options
        except Exception:
            pass
        return "", "", []

    def _normalize_obs(self, raw: np.ndarray, card_options: list[str] = None, menu_flags: str = "") -> np.ndarray:
        can_reroll = 1.0 if "[reroll]" in menu_flags else 0.0
        can_banish = 1.0 if "[banish]" in menu_flags else 0.0
        banish_active = 1.0 if "[banish_active]" in menu_flags else 0.0
        
        hp_ratio = float(np.clip(raw.item(1) / max(abs(raw.item(2)), 1.0), 0.0, 1.0))
        xp_ratio = float(np.clip(raw.item(3) / max(raw.item(4), 1.0), 0.0, 1.0))
        
        px_norm = float(np.clip(raw.item(5) / 7.2, -1.0, 1.0))
        py_norm = float(np.clip(raw.item(6) / 10.0, -1.0, 1.0))
        
        has_gem = 1.0 if raw.item(7) > 0.5 else 0.0
        gdx = float(raw.item(8))
        gdy = float(raw.item(9))
        g_dist = math.hypot(gdx, gdy)
        if has_gem > 0.5 and g_dist > 0.01:
            gem_dir_x = gdx / g_dist
            gem_dir_y = gdy / g_dist
            gem_dist_norm = float(np.clip(g_dist / 12.0, 0.0, 1.0))
        else:
            gem_dir_x, gem_dir_y, gem_dist_norm = 0.0, 0.0, 1.0

        def norm_vec(vx, vy):
            if abs(vx) > 50.0 or abs(vy) > 50.0:
                return 0.0, 0.0
            return float(np.clip(vx / 8.0, -1.0, 1.0)), float(np.clip(vy / 10.0, -1.0, 1.0))

        e1x, e1y = norm_vec(raw.item(10), raw.item(11))
        e2x, e2y = norm_vec(raw.item(12), raw.item(13))
        e3x, e3y = norm_vec(raw.item(14), raw.item(15))

        low_ex_norm = float(np.clip(raw.item(17) / 7.2, -1.0, 1.0)) if raw.item(18) < 50.0 else 0.0
        low_ey_norm = float(np.clip(raw.item(18) / 10.0, -1.0, 1.0)) if raw.item(18) < 50.0 else 1.0

        p1x, p1y = norm_vec(raw.item(20), raw.item(21))
        p2x, p2y = norm_vec(raw.item(22), raw.item(23))
        p3x, p3y = norm_vec(raw.item(24), raw.item(25))
        p4x, p4y = norm_vec(raw.item(26), raw.item(27))

        best_aim_vx = float(np.clip(raw.item(28) / 7.2, -1.0, 1.0))
        best_aim_vy = float(np.clip(raw.item(29) / 10.0, -1.0, 1.0))
        is_tactician = 1.0 if float(raw.item(19)) < -0.5 else 0.0

        # Признаки меню и хеши карточек (без card_stats.json)
        is_menu = 1.0 if int(raw.item(0)) == 1 else 0.0
        opts = card_options or []
        opts_count_norm = float(np.clip(len(opts) / 5.0, 0.0, 1.0))
        slot_hashes = [hash_card_name(opts[i]) if i < len(opts) else 0.0 for i in range(5)]

        if self.episode_picked_cards:
            build_hash_mean = float(np.mean([hash_card_name(c) for c in self.episode_picked_cards.keys()]))
        else:
            build_hash_mean = 0.0

        return np.array((
            hp_ratio, xp_ratio, px_norm, py_norm,
            has_gem, gem_dir_x, gem_dir_y, gem_dist_norm,
            e1x, e1y, e2x, e2y, e3x, e3y,
            low_ex_norm, low_ey_norm,
            p1x, p1y, p2x, p2y, p3x, p3y, p4x, p4y,
            best_aim_vx, best_aim_vy, is_tactician,
            is_menu, opts_count_norm,
            slot_hashes[0], slot_hashes[1], slot_hashes[2], slot_hashes[3], slot_hashes[4],
            build_hash_mean,
            can_reroll, can_banish, banish_active
        ), dtype=np.float32)

    def _aim_by_vector(self, aim_x: float, aim_y: float, px: float, py: float, force_click: bool = False):
        """Ставит прицел в любую точку ямы строго выше героя (py + 0.5 .. 9.2), сохраняя угол выше пунктирной линии."""
        min_world_y = float(np.clip(py + 0.5, -8.8, 9.2))
        world_x = float(np.clip(aim_x * 7.1, -7.1, 7.1))
        world_y = float(np.clip(aim_y * 9.3, min_world_y, 9.2))

        # Проверяем угол от героя (px, py) до точки прицела (world_x, world_y)
        dx = world_x - px
        dy = world_y - py
        dist = math.hypot(dx, dy)
        min_aim_y = 0.20

        if dist < 0.25:
            world_y = min(py + 3.0, 9.2)
        elif (dy / dist) < min_aim_y:
            # Поднимаем точку прицела по вертикали так, чтобы луч от героя шёл выше пунктирной линии
            horiz = max(abs(dx), 0.5)
            min_dy = horiz * (min_aim_y / math.sqrt(1.0 - min_aim_y * min_aim_y))
            world_y = float(np.clip(py + min_dy, min_world_y, 9.2))

        left, top, w, h = get_game_client_rect()
        rel_x = 0.500 + world_x * (0.195 / 7.1)
        rel_y = 0.060 + (8.8 - world_y) * (0.790 / 18.6)
        rel_x = max(0.305, min(0.695, rel_x))
        rel_y = max(0.060, min(0.850, rel_y))

        screen_x = int(left + w * rel_x)
        screen_y = int(top + h * rel_y)

        self.bot_acting = True
        try:
            ctypes.windll.user32.SetCursorPos(max(left, screen_x - 3), screen_y)
            time.sleep(0.015)
            ctypes.windll.user32.SetCursorPos(screen_x, screen_y)
            time.sleep(0.01)
            now = time.time()
            if force_click or (now - self.last_click_time >= 0.45):
                ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)
                time.sleep(0.02)
                ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)
                self.last_click_time = now
        finally:
            self.bot_acting = False

    def step(self, action):
        self._update_human_mode_state()
        info = {"human_mode": self.human_mode, "human_action": None}

        current_raw = self._read_raw_from_plugin()
        current_state_code = int(current_raw.item(0))

        # Если игрок на базе или в главном меню — ждём возвращения в бой, не отдавая пустые шаги в PPO
        if current_state_code == 3:
            if not self.on_base:
                self.on_base = True
                self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
                if callable(self.on_return_to_base_callback):
                    self.on_return_to_base_callback()
                print("\n[ПАУЗА] Обучение и бот на паузе — вы находитесь на базе (или в меню).")
            self.frozen_ticks = 0

            while current_state_code == 3:
                if keyboard.is_pressed('f12'):
                    break
                time.sleep(0.2)
                current_raw = self._read_raw_from_plugin()
                current_state_code = int(current_raw.item(0))

            if current_state_code != 3:
                self.on_base = False
                self.last_damage_time = time.time()
                print("\n[СТАРТ] Вы вернулись в бой — обучение и бот возобновили работу!")

        act_arr = np.asarray(action, dtype=np.float32).flatten()
        move_x = float(np.clip(act_arr[0], -1.0, 1.0))
        move_y = float(np.clip(act_arr[1], -1.0, 1.0))
        aim_x = float(np.clip(act_arr[2], -1.0, 1.0))
        aim_y = float(np.clip(act_arr[3], -1.0, 1.0))
        card_choice_val = float(np.clip(act_arr[4], -1.0, 1.0)) if len(act_arr) > 4 else 0.0
        menu_special_val = float(np.clip(act_arr[5], -1.0, 1.0)) if len(act_arr) > 5 else 0.0
        
        card_pick_bonus = 0.0
        
        if self.human_mode:
            recorded_action = self._get_human_action()
            info["human_action"] = recorded_action
            info["human_menu_click"] = getattr(self, "_last_human_menu_click", False)
            if info["human_menu_click"]:
                self.next_card_choose_time = time.time() + 0.75
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
        else:
            actual_override = getattr(self, "override_action", None)
            if actual_override is not None:
                move_x = float(actual_override[0])
                move_y = float(actual_override[1])
                aim_x = float(actual_override[2])
                aim_y = float(actual_override[3])

            if actual_override is None:
                alpha = 0.45
                self.smooth_move_x = alpha * move_x + (1.0 - alpha) * self.smooth_move_x
                self.smooth_move_y = alpha * move_y + (1.0 - alpha) * self.smooth_move_y
                move_x = self.smooth_move_x
                move_y = self.smooth_move_y
            else:
                self.smooth_move_x = move_x
                self.smooth_move_y = move_y

            # Нормализуем вектор движения, если длина > 1
            m_len = math.hypot(move_x, move_y)
            if m_len > 1.0:
                move_x /= m_len
                move_y /= m_len

            card_pick_bonus = 0.0
            picked_name, menu_flags, card_options = self._read_cards_from_plugin()
            if picked_name and picked_name != self.last_seen_picked_name:
                self.last_seen_picked_name = picked_name
                if picked_name not in self.episode_picked_cards:
                    self.episode_picked_cards[picked_name] = self.episode_net_reward
                    
            is_tactician = (float(current_raw.item(19)) < -0.5)
            raw_ev = int(current_raw.item(16))
            has_dmg_sprites = (abs(raw_ev) >= 1000)
            cur_ecnt = abs(raw_ev) % 1000
            cur_low_ey = float(current_raw.item(18))
            tactician_waiting_balls = False

            if current_state_code == 0 and is_tactician:
                now_t = time.time()
                px_w = float(current_raw.item(5))
                py_w = float(current_raw.item(6))
                # Округляем до 0 знаков (целые клетки), чтобы дрожание минибосса перед прыжком (!) не сбрасывало таймер
                enemy_snap = (
                    cur_ecnt,
                    round(px_w + float(current_raw.item(10)), 0),
                    round(py_w + float(current_raw.item(11)), 0),
                    round(px_w + float(current_raw.item(12)), 0),
                    round(py_w + float(current_raw.item(13)), 0),
                    round(float(current_raw.item(17)), 0),
                    round(cur_low_ey, 0),
                )

                tac_phase = getattr(self, "tac_phase", "WAIT_TURN")

                if tac_phase == "WAIT_TURN":
                    move_x = 0.0
                    move_y = 0.0
                    tactician_waiting_balls = True

                    prev_ecnt = getattr(self, "tac_prev_ecnt", cur_ecnt)
                    prev_low_ey = getattr(self, "tac_prev_low_ey", cur_low_ey)

                    if has_dmg_sprites or cur_ecnt < prev_ecnt:
                        self.last_damage_dealt_time = now_t

                    if (now_t - getattr(self, "tac_shot_time", 0.0)) >= 0.6:
                        if (cur_ecnt > 0 and prev_low_ey < 50.0 and cur_low_ey < prev_low_ey - 0.25) or (cur_ecnt > prev_ecnt):
                            self.tac_enemies_moved = True

                    prev_snap = getattr(self, "tac_enemy_snap", None)
                    if enemy_snap != prev_snap:
                        self.tac_enemy_snap = enemy_snap
                        self.tac_still_since = now_t
                    else:
                        still_dur = now_t - getattr(self, "tac_still_since", now_t)
                        shot_snap = getattr(self, "tac_shot_enemy_snap", None)
                        ready_after_move = getattr(self, "tac_enemies_moved", False) and still_dur >= 1.0
                        ready_initial_or_recall = (shot_snap is None) and still_dur >= 1.0

                        if ready_after_move or ready_initial_or_recall:
                            self.tac_phase = "MOVE_AND_SHOOT"
                            self.tactician_move_start = now_t
                            self.tactician_has_shot = False
                            tactician_waiting_balls = False

                    # Если враг трясётся перед прыжком (!) или шары летают без урона 5с -> отзываем шары и начинаем ход
                    if self.tac_phase == "WAIT_TURN" and (now_t - self.last_damage_dealt_time) >= 5.0:
                        print("\n[ТАКТИК] 5с без спрайтов урона — нажимаем ПКМ и начинаем новый ход!")
                        self.bot_acting = True
                        try:
                            click_right_mouse_button()
                        finally:
                            self.bot_acting = False
                        self.last_recall_time = now_t
                        self.last_damage_dealt_time = now_t
                        # Сразу даём герою отбежать от прыгающего минибосса и выстрелить!
                        self.tac_phase = "MOVE_AND_SHOOT"
                        self.tactician_move_start = now_t
                        self.tactician_has_shot = False
                        tactician_waiting_balls = False

                elif tac_phase == "MOVE_AND_SHOOT":
                    tactician_waiting_balls = False
                    elapsed = now_t - self.tactician_move_start
                    if elapsed >= 2.5:
                        move_x = 0.0
                        move_y = 0.0
                        if not self.tactician_has_shot or (now_t - self.last_click_time >= 0.8):
                            shoot_ax = aim_x if elapsed < 3.5 else float(np.clip(current_raw.item(28) / 7.2, -1.0, 1.0))
                            shoot_ay = aim_y if elapsed < 3.5 else float(np.clip(current_raw.item(29) / 10.0, -1.0, 1.0))
                            self._aim_by_vector(shoot_ax, shoot_ay, px_w, py_w, force_click=True)
                            self.tactician_has_shot = True
                            self.last_damage_dealt_time = now_t
                            self.tac_shot_enemy_snap = enemy_snap
                            self.tac_shot_time = now_t
                            self.tac_enemies_moved = False
                            self.tac_enemy_snap = enemy_snap
                            self.tac_still_since = now_t
                            self.tac_phase = "WAIT_TURN"

                self.tac_prev_ecnt = cur_ecnt
                self.tac_prev_low_ey = cur_low_ey
            else:
                self.tac_phase = "WAIT_TURN"
                self.tac_shot_enemy_snap = None
                self.tac_enemies_moved = False
                self.tac_enemy_snap = None
                self.tac_still_since = time.time()
                self.tac_prev_ecnt = cur_ecnt
                self.tac_prev_low_ey = cur_low_ey

            if current_state_code == 1:
                now_ui = time.time()
                if now_ui >= self.next_card_choose_time:
                    if card_options:
                        num_opts = len(card_options)
                        non_res_indices = [
                            i for i, opt in enumerate(card_options)
                            if opt and not self._is_resource_card(opt)
                        ]

                        # Если выпали ТОЛЬКО ресурсы — берём равномерно по наименьшему picks
                        if not non_res_indices:
                            best_res_idx = 0
                            min_p = float("inf")
                            for i, opt in enumerate(card_options):
                                clean = opt.replace("[sel]", "").strip()
                                p = self.resource_picks.get(clean, 0)
                                if p < min_p:
                                    min_p = p
                                    best_res_idx = i
                            ui_btn_to_press = best_res_idx
                            chosen_name = card_options[best_res_idx]
                            self._record_resource_pick(chosen_name)
                            print(f"[РЕСУРС] {chosen_name} (picks={min_p + 1}, слот {best_res_idx}/{num_opts - 1})")
                            self.next_card_choose_time = now_ui + 0.70
                        else:
                            can_reroll = "[reroll]" in menu_flags
                            can_banish = "[banish]" in menu_flags
                            banish_active = "[banish_active]" in menu_flags

                            if not banish_active and menu_special_val > 0.35 and can_reroll:
                                ui_btn_to_press = 10
                                print(f"[НЕЙРОСЕТЬ | ПЕРЕБРОС] Нажимаем Бесплатный переброс (выход={menu_special_val:+.2f})")
                                self.next_card_choose_time = now_ui + 0.85
                            elif not banish_active and menu_special_val < -0.35 and can_banish:
                                ui_btn_to_press = 11
                                print(f"[НЕЙРОСЕТЬ | СБРОС] Активируем режим исключения карты (выход={menu_special_val:+.2f})")
                                self.next_card_choose_time = now_ui + 0.65
                            else:
                                # Боевые карты/эволюции/слияния выбирает нейросеть (взятие или исключение)
                                norm_pos = (card_choice_val + 1.0) * 0.5
                                chosen_idx = non_res_indices[min(int(norm_pos * len(non_res_indices)), len(non_res_indices) - 1)]

                                if "[sel]" in card_options[chosen_idx] and len(non_res_indices) > 1:
                                    valid_indices = [i for i in non_res_indices if "[sel]" not in card_options[i]]
                                    if valid_indices:
                                        chosen_idx = valid_indices[min(int(norm_pos * len(valid_indices)), len(valid_indices) - 1)]

                                ui_btn_to_press = chosen_idx
                                chosen_name = card_options[chosen_idx]
                                mode_tag = "ИСКЛЮЧЕНИЕ КАРТЫ" if banish_active else "ВЫБОР"
                                if num_opts > 1 or banish_active:
                                    print(f"[НЕЙРОСЕТЬ | {mode_tag}] {chosen_name} (слот {chosen_idx}/{num_opts - 1}, выход={card_choice_val:+.2f})")

                                is_long_anim = (not banish_active) and chosen_name.startswith(("evo:", "combo:"))
                                self.next_card_choose_time = now_ui + (1.20 if is_long_anim else 1.05)
                    else:
                        ui_btn_to_press = -1
                        self.next_card_choose_time = now_ui + 0.25
                else:
                    ui_btn_to_press = -1
            else:
                ui_btn_to_press = -1

            self._send_to_plugin(
                active=True,
                move_x=move_x,
                move_y=move_y,
                time_scale=TIME_SCALE,
                ui_btn=ui_btn_to_press
            )

            if current_state_code == 0 and not is_tactician:
                px_cur = float(current_raw.item(5))
                py_cur = float(current_raw.item(6))
                check_vals = (
                    round(float(current_raw.item(3)), 3),
                    round(px_cur, 3),
                    round(py_cur, 3),
                    round(float(current_raw.item(10)), 3),
                    round(float(current_raw.item(11)), 3),
                )
                if check_vals == self.last_frozen_state:
                    self.frozen_ticks += 1
                else:
                    self.last_frozen_state = check_vals
                    self.frozen_ticks = 0

                # Если пошаговый герой (Тактик) ждёт выстрела (2-5 тиков без движения)
                if 2 <= self.frozen_ticks <= 5 and int(current_raw.item(16)) > 0:
                    self._aim_by_vector(aim_x, aim_y, px_cur, py_cur, force_click=True)
                elif self.frozen_ticks >= 6:
                    self._send_to_plugin(
                        active=True,
                        move_x=0.0,
                        move_y=0.0,
                        time_scale=TIME_SCALE,
                        ui_btn=self.frozen_ticks % 4
                    )
                elif self.frozen_ticks == 0:
                    self._aim_by_vector(aim_x, aim_y, px_cur, py_cur, force_click=False)

            elif current_state_code == 1:
                self.frozen_ticks = 0
                time.sleep(0.02)

        time.sleep(0.05)

        raw = self._read_raw_from_plugin()
        _, next_menu_flags, next_card_options = self._read_cards_from_plugin()
        obs = self._normalize_obs(raw, next_card_options, next_menu_flags)

        state_code = int(raw.item(0))
        cur_hp = float(raw.item(1))
        raw_max_hp = float(raw.item(2))
        just_revived = (raw_max_hp < 0.0)
        max_hp = max(abs(raw_max_hp), 1.0)
        cur_xp = float(raw.item(3))
        py_cur = float(raw.item(6))
        has_gem = float(raw.item(7)) > 0.5
        gem_dx = float(raw.item(8))
        gem_dy = float(raw.item(9))
        e1_dx = float(raw.item(10))
        e1_dy = float(raw.item(11))
        raw_enemy_val = int(raw.item(16))
        abs_enemy_val = abs(raw_enemy_val)
        balls_hitting_or_idle = (abs_enemy_val >= 1000)
        enemy_count = abs_enemy_val % 1000
        lowest_enemy_y = float(raw.item(18))
        raw_pk = int(raw.item(19))
        pickup_count = abs(raw_pk + 1) if raw_pk < 0 else raw_pk
        p1_dx = float(raw.item(20))
        p1_dy = float(raw.item(21))
        best_aim_x = float(np.clip(raw.item(28) / 7.2, -1.0, 1.0))
        best_aim_y = float(np.clip(raw.item(29) / 10.0, -1.0, 1.0))        
        reward = 0.0
        terminated = False
        truncated = False

        if state_code == 2:
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
            time_survival_bonus = min(self.survival_steps * 0.03, 30.0)
            reward = -10.0 + time_survival_bonus
            terminated = True
            return obs, reward, terminated, truncated, info

        if state_code == 0:
            self.survival_steps += 1
            is_tactician_now = (raw_pk < 0)
            if self.in_menu:
                if just_revived:
                    reward -= 8.0
                    self.revive_grace_ticks = 12
                else:
                    fast_menu_bonus = 1.0 if self.steps_in_menu <= 10 else 0.0
                    reward += 5.0 + fast_menu_bonus
                self.in_menu = False
                self.steps_in_menu = 0
                self.last_damage_time = time.time()
                self.last_hp = cur_hp
                self.last_xp = cur_xp
                self.last_enemy_count = enemy_count
                self.last_pickup_count = pickup_count
                self.last_gem_dist = None
            elif locals().get("tactician_waiting_balls", False):
                # Во время ожидания полёта шаров у Тактика учитываем ТОЛЬКО:
                # 1) убийство врагов, 2) подбор XP, 3) изменение HP (отзыв по ПКМ управляется в фазе WAIT_TURN)
                if enemy_count < self.last_enemy_count:
                    if self.revive_grace_ticks == 0:
                        killed = self.last_enemy_count - enemy_count
                        reward += 1.0 * min(killed, 4)
                self.last_enemy_count = enemy_count

                if cur_xp > self.last_xp:
                    reward += 1.0
                self.last_xp = cur_xp
                self.last_pickup_count = pickup_count
                self.last_gem_dist = None

                hp_diff = cur_hp - self.last_hp
                if abs(hp_diff) > 0.01:
                    if not (self.revive_grace_ticks > 0 and hp_diff > 0):
                        hp_ratio_delta = hp_diff / max_hp
                        reward += float(np.clip(hp_ratio_delta * 12.0, -5.0, 5.0))
                self.last_hp = cur_hp

                if self.revive_grace_ticks > 0:
                    self.revive_grace_ticks -= 1
            else:
                reward += min(0.08 + (self.survival_steps * 0.0002), 0.35)

                jerk = math.hypot(move_x - self.prev_move_x, move_y - self.prev_move_y)
                if jerk > 0.6:
                    reward -= 0.08 * (jerk - 0.6)
                self.prev_move_x = move_x
                self.prev_move_y = move_y

                # Награда за точность попадания точки прицела в расчётную точку в яме
                aim_dist = math.hypot(aim_x - best_aim_x, aim_y - best_aim_y)
                if aim_dist < 0.35:
                    reward += 0.15 * (1.0 - aim_dist / 0.35)

                now = time.time()
                if is_tactician_now or balls_hitting_or_idle or enemy_count < self.last_enemy_count:
                    self.last_damage_dealt_time = now

                if (
                    not is_tactician_now
                    and enemy_count > 0
                    and (now - self.last_damage_dealt_time) >= 5.0
                    and (now - self.last_recall_time) >= 3.5
                ):
                    print("\n[ТАКТИК] 5с без попаданий шаров — нажимаем ПКМ для отзыва!")
                    self.bot_acting = True
                    try:
                        click_right_mouse_button()
                    finally:
                        self.bot_acting = False
                    self.last_recall_time = now
                    self.last_damage_dealt_time = now
                    
                if enemy_count < self.last_enemy_count:
                    if self.revive_grace_ticks == 0:
                        killed = self.last_enemy_count - enemy_count
                        reward += 1.0 * min(killed, 4)
                self.last_enemy_count = enemy_count

                # Контроль линии поля (только для реального времени, не для пошагового Тактика)
                enemy_past_midfield = (lowest_enemy_y < 0.0)
                if not is_tactician_now:
                    enemy_below_player = (enemy_count > 0 and lowest_enemy_y < py_cur)
                    if enemy_below_player:
                        depth_below = min((py_cur - lowest_enemy_y) / 10.0, 1.0)
                        reward -= (0.30 + 0.50 * depth_below)

                    if enemy_past_midfield:
                        depth_past_mid = min(-lowest_enemy_y / 10.0, 1.0)
                        reward -= (0.20 + 0.45 * depth_past_mid)
                    elif enemy_count > 0 and lowest_enemy_y > 2.0:
                        reward += 0.10

                if cur_xp > self.last_xp:
                    reward += 1.0
                    self.last_gem_dist = None
                elif pickup_count < self.last_pickup_count:
                    missed = self.last_pickup_count - pickup_count
                    reward -= 0.7 * min(missed, 3)
                    self.last_gem_dist = None
                self.last_xp = cur_xp
                self.last_pickup_count = pickup_count
                
                if has_gem:
                    cur_gem_dist = math.hypot(gem_dx, gem_dy)
                    if self.last_gem_dist is not None:
                        diff = self.last_gem_dist - cur_gem_dist
                        reward += float(np.clip(diff * 1.5, -0.25, 0.35))
                    self.last_gem_dist = cur_gem_dist
                else:
                    self.last_gem_dist = None

                hp_ratio = cur_hp / max_hp
                danger_mult = 1.0 + 1.5 * (1.0 - hp_ratio)

                nearest_enemy_dist = math.hypot(e1_dx, e1_dy)
                if not enemy_past_midfield and nearest_enemy_dist < 1.2:
                    reward -= 0.35 * danger_mult

                nearest_proj_dist = math.hypot(p1_dx, p1_dy)
                if nearest_proj_dist < 1.5:
                    reward -= 0.50 * ((1.5 - nearest_proj_dist) / 1.5)

                # Симметричный контроль здоровья + защита от фарма награды на отхиле после воскрешения
                hp_diff = cur_hp - self.last_hp
                if abs(hp_diff) > 0.01:
                    if not (self.revive_grace_ticks > 0 and hp_diff > 0):
                        hp_ratio_delta = hp_diff / max_hp
                        reward += float(np.clip(hp_ratio_delta * 12.0, -5.0, 5.0))
                self.last_hp = cur_hp

                if self.revive_grace_ticks > 0:
                    self.revive_grace_ticks -= 1
        else:
            self.last_gem_dist = None
            if not self.in_menu:
                reward += 2.0
                self.in_menu = True
                self.steps_in_menu = 1
            else:
                self.steps_in_menu += 1

        self.episode_net_reward += reward
        reward += card_pick_bonus
        self.episode_net_reward += reward
        info["tactician_waiting"] = locals().get("tactician_waiting_balls", False)
        return obs, reward, terminated, truncated, info

    def reset(self, seed=None, options=None):
        super().reset(seed=seed)
        self.steps_in_menu = 0
        self.survival_steps = 0
        self.revive_grace_ticks = 0
        self.in_menu = False
        self.on_base = False
        self.last_gem_dist = None
        self.last_aim_vec = (0.0, 1.0)
        self.last_frozen_state = None
        self.frozen_ticks = 0
        self.tactician_move_start = None
        self.tactician_has_shot = False
        self.tactician_wait_start = None
        self.last_tactician_enemy_y = 99.0
        self.last_tactician_enemy_cnt = 0
        self.tac_phase = "WAIT_TURN"
        self.tac_shot_enemy_snap = None
        self.tac_enemies_moved = False
        self.tac_enemy_snap = None


        self.smooth_move_x = 0.0
        self.smooth_move_y = 0.0
        self.prev_move_x = 0.0
        self.prev_move_y = 0.0

        self.last_damage_time = time.time()
        self.last_damage_dealt_time = time.time()
        self.last_recall_time = time.time()
        self.next_card_choose_time = 0.0
        self.last_click_time = 0.0

        self.episode_picked_cards = {}
        self.episode_net_reward = 0.0

        # Отключаем перехват управления и ждём, пока игрок не выйдет с базы в новый бой
        self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
        time.sleep(0.2)

        raw = self._read_raw_from_plugin()
        if int(raw.item(0)) == 3:
            self.on_base = True
            if callable(self.on_return_to_base_callback):
                self.on_return_to_base_callback()
            print("\n[ПАУЗА] Ожидание старта нового забега с базы...")
            while int(raw.item(0)) == 3:
                if keyboard.is_pressed('f12'):
                    break
                time.sleep(0.2)
                raw = self._read_raw_from_plugin()
            if int(raw.item(0)) != 3:
                self.on_base = False
                print("\n[СТАРТ] Новый забег начался — обучение и бот возобновили работу!")

        self.last_hp = float(raw.item(1))
        self.last_xp = float(raw.item(3))
        self.last_enemy_count = abs(int(raw.item(16))) % 1000
        raw_pk_init = int(raw.item(19))
        self.last_pickup_count = abs(raw_pk_init + 1) if raw_pk_init < 0 else raw_pk_init
        _, init_flags, init_cards = self._read_cards_from_plugin()
        return self._normalize_obs(raw, init_cards, init_flags), {}
