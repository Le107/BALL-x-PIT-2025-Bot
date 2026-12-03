import time
import math
import mmap
import ctypes
from ctypes import wintypes
import numpy as np
import pydirectinput
import keyboard
from pynput import mouse, keyboard as pynput_kb
import gymnasium as gym
from gymnasium import spaces

pydirectinput.PAUSE = 0
pydirectinput.FAILSAFE = False

TIME_SCALE = 1.0

user32 = ctypes.windll.user32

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
        
        # Двухканальное управление для нейросети:
        # Канал 0: 9 действий движения (0: стоять, 1..8: направления)
        # Канал 1: 110 квадратов прицеливания (сетка 11x10, адаптируется под 7, 9 и 11 колонок)
        self.action_space = spaces.MultiDiscrete((9, 110))
        
        # 21 нормализованный признак строго в диапазоне [-1.0 .. 1.0]
        self.observation_space = spaces.Box(low=-1.5, high=1.5, shape=(21,), dtype=np.float32)
        
        self.mmf = mmap.mmap(-1, 1024, tagname="BallXPitBotMem")
        self.raw_data = np.zeros(25, dtype=np.float32)
        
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
        self.aim_tick = 0
        self.last_aim_sector = -1
        self.last_frozen_state = None
        self.frozen_ticks = 0

        self.human_mode = False
        self.bot_acting = False
        self.last_human_input_time = 0.0
        self.human_timeout = 2.0
        self.last_click = None

        self.mouse_listener = mouse.Listener(on_move=self._on_mouse_move, on_click=self._on_mouse_click)
        self.mouse_listener.start()
        self.kb_listener = pynput_kb.Listener(on_press=self._on_key_press)
        self.kb_listener.start()

    def _to_screen(self, rel_x: float, rel_y: float):
        # Жёсткий запрет на клики в правый верхний угол (кнопки скорости 1/4, 1/2, >, >>, >>>)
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
        if not self.bot_acting and pressed and button == mouse.Button.left:
            self._trigger_human_mode()
            self.last_click = (x, y)

    def _on_key_press(self, key):
        if self.bot_acting:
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

        move_act = 0
        if up_k and left_k: move_act = 5
        elif up_k and right_k: move_act = 6
        elif down_k and left_k: move_act = 7
        elif down_k and right_k: move_act = 8
        elif left_k: move_act = 1
        elif right_k: move_act = 2
        elif up_k: move_act = 3
        elif down_k: move_act = 4

        aim_act = int(self.raw_data.item(24))
        if self.last_click is not None:
            cx, cy = self.last_click
            self.last_click = None
            left, top, w, h = get_game_client_rect()
            rel_x = (cx - left) / max(w, 1)
            rel_y = (cy - top) / max(h, 1)
            col = int(np.clip(round((rel_x - 0.500) / 0.065 + 5), 0, 10))
            row = int(np.clip(round((rel_y - 0.060) / ((0.850 - 0.060) / 9.0)), 0, 9))
            aim_act = row * 11 + col

        return (move_act, aim_act)

    def _send_to_plugin(self, active: bool, move_x: float, move_y: float, time_scale: float, ui_btn: int = -1):
        msg = f"{time.time():.4f}|{1 if active else 0}|{move_x:.2f}|{move_y:.2f}|{time_scale:.2f}|{ui_btn}"
        raw = msg.encode("utf-8")[:511]
        padded = raw + b"\x00" * (512 - len(raw))
        self.mmf.seek(512)
        self.mmf.write(padded)

    def _read_raw_from_plugin(self):
        try:
            self.mmf.seek(0)
            raw = self.mmf.read(512).rstrip(b"\x00").decode("utf-8")
            parts = raw.split(";")
            if len(parts) == 25:
                self.raw_data = np.array(tuple(float(x) for x in parts), dtype=np.float32)
        except Exception:
            pass
        return self.raw_data.copy()

    def _normalize_obs(self, raw: np.ndarray) -> np.ndarray:
        hp_ratio = np.clip(raw.item(1) / max(raw.item(2), 1.0), 0.0, 1.0)
        xp_ratio = np.clip(raw.item(3) / max(raw.item(4), 1.0), 0.0, 1.0)
        
        px_norm = np.clip(raw.item(5) / 7.2, -1.0, 1.0)
        py_norm = np.clip(raw.item(6) / 10.0, -1.0, 1.0)
        
        has_gem = 1.0 if raw.item(7) > 0.5 else 0.0
        gdx = float(raw.item(8))
        gdy = float(raw.item(9))
        g_dist = math.hypot(gdx, gdy)
        if has_gem > 0.5 and g_dist > 0.01:
            gem_dir_x = gdx / g_dist
            gem_dir_y = gdy / g_dist
            gem_dist_norm = np.clip(g_dist / 12.0, 0.0, 1.0)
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

        best_aim_norm = (float(raw.item(24)) - 54.5) / 54.5

        return np.array((
            hp_ratio, xp_ratio, px_norm, py_norm,
            has_gem, gem_dir_x, gem_dir_y, gem_dist_norm,
            e1x, e1y, e2x, e2y, e3x, e3y,
            low_ex_norm, low_ey_norm,
            p1x, p1y, p2x, p2y,
            best_aim_norm
        ), dtype=np.float32)

    def _aim_by_cell(self, cell_idx: int):
        """Наводит прицел в центр выбранного квадрата сетки 11x10 (индекс 0..109)"""
        self.aim_tick += 1
        if self.aim_tick % 3 != 0 and cell_idx == self.last_aim_sector:
            return
        self.last_aim_sector = cell_idx

        safe_cell = max(0, min(109, int(cell_idx)))
        col = safe_cell % 11  # 0..10 (col 5 = центр 0.500)
        row = safe_cell // 11 # 0..9 (сверху вниз)

        # Строго внутри стен игровой ямы на экране (от 0.305 слева до 0.695 справа при любой ширине сетки 7/9/11)
        aim_rx = 0.305 + col * ((0.695 - 0.305) / 10.0)
        aim_ry = 0.060 + row * ((0.850 - 0.060) / 9.0)

        self.bot_acting = True
        try:
            pydirectinput.moveTo(*self._to_screen(aim_rx, aim_ry))
            pydirectinput.click()
            time.sleep(0.03)
        finally:
            self.bot_acting = False

    def step(self, action):
        self._update_human_mode_state()
        info = {"human_mode": self.human_mode, "human_action": None}

        current_raw = self._read_raw_from_plugin()
        current_state_code = int(current_raw.item(0))
        cur_hp_check = float(current_raw.item(1))
        tgt_xp_check = float(current_raw.item(4))

        # Если GameMgr.I == null (игрок на базе или в главном меню) — ставим бота на паузу
        if current_state_code == 3:
            if not self.on_base:
                self.on_base = True
                print("\n[ПАУЗА] Бот на паузе — вы находитесь на базе (или в меню).")
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
            self.frozen_ticks = 0
            time.sleep(0.2)
            obs = self._normalize_obs(current_raw)
            return obs, 0.0, False, False, info
        elif self.on_base:
            self.on_base = False
            print("\n[СТАРТ] Вы вернулись в бой — бот возобновил работу!")

        move_act = int(action.item(0)) if hasattr(action, "item") else int(action.__getitem__(0))
        aim_act = int(action.item(1)) if hasattr(action, "item") else int(action.__getitem__(1))

        if self.human_mode:
            recorded_action = self._get_human_action()
            info["human_action"] = recorded_action
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
        else:
            actual_override = getattr(self, "override_action", None)
            if actual_override is not None:
                move_act = int(actual_override.__getitem__(0))
                aim_act = int(actual_override.__getitem__(1))

            move_x, move_y = 0.0, 0.0
            if move_act == 1: move_x = -1.0
            elif move_act == 2: move_x = 1.0
            elif move_act == 3: move_y = 1.0
            elif move_act == 4: move_y = -1.0
            elif move_act == 5: move_x, move_y = -0.7, 0.7
            elif move_act == 6: move_x, move_y = 0.7, 0.7
            elif move_act == 7: move_x, move_y = -0.7, -0.7
            elif move_act == 8: move_x, move_y = 0.7, -0.7

            ui_btn_to_press = (move_act % 4) if current_state_code == 1 else -1

            self._send_to_plugin(
                active=True,
                move_x=move_x,
                move_y=move_y,
                time_scale=TIME_SCALE,
                ui_btn=ui_btn_to_press
            )

            if current_state_code == 0:
                # Проверяем, не стоит ли игра на паузе (окно Р/С/Р, чертежа или сундука)
                check_vals = (
                    round(float(current_raw.item(3)), 3),
                    round(float(current_raw.item(5)), 3),
                    round(float(current_raw.item(6)), 3),
                    round(float(current_raw.item(10)), 3),
                    round(float(current_raw.item(11)), 3),
                )
                if check_vals == self.last_frozen_state:
                    self.frozen_ticks += 1
                else:
                    self.last_frozen_state = check_vals
                    self.frozen_ticks = 0

                # Сразу блокируем прицеливание при первом же кадре замирания и передаём управление плагину
                if self.frozen_ticks >= 3:
                    self._send_to_plugin(
                        active=True,
                        move_x=0.0,
                        move_y=0.0,
                        time_scale=TIME_SCALE,
                        ui_btn=self.frozen_ticks % 4
                    )
                elif self.frozen_ticks == 0:
                    self._aim_by_cell(aim_act)

            elif current_state_code == 1:
                self.frozen_ticks = 0
                # Плагин уже получил ui_btn выше и сам нажимает карточки, Р/С/Р, шары и "Да" в памяти
                time.sleep(0.03)

        time.sleep(0.07)

        raw = self._read_raw_from_plugin()
        obs = self._normalize_obs(raw)

        state_code = int(raw.item(0))
        cur_hp = float(raw.item(1))
        cur_xp = float(raw.item(3))
        has_gem = float(raw.item(7)) > 0.5
        gem_dx = float(raw.item(8))
        gem_dy = float(raw.item(9))
        e1_dx = float(raw.item(10))
        e1_dy = float(raw.item(11))
        enemy_count = int(raw.item(16))
        lowest_enemy_y = float(raw.item(18))
        pickup_count = int(raw.item(19))
        p1_dx = float(raw.item(20))
        p1_dy = float(raw.item(21))
        best_aim = int(raw.item(24))

        reward = 0.0
        terminated = False
        truncated = False

        if state_code == 2:
            # Даём плагину ~3.0 сек, чтобы пройти цепочку: "Хорошо" -> "Награда урожая" -> "Продолжить задание"
            if not self.human_mode:
                for step_idx in range(10):
                    self._send_to_plugin(active=True, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=90 + step_idx)
                    time.sleep(0.3)
                    recheck_raw = self._read_raw_from_plugin()
                    if int(recheck_raw.item(0)) != 2:
                        reward += 15.0  # Бонус за победу над боссом и выход в бесконечный режим
                        self.last_hp = float(recheck_raw.item(1))
                        self.last_xp = float(recheck_raw.item(3))
                        self.last_enemy_count = int(recheck_raw.item(16))
                        self.last_pickup_count = int(recheck_raw.item(19))
                        self.last_gem_dist = None
                        return self._normalize_obs(recheck_raw), reward, False, False, info

            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
            time_survival_bonus = min(self.survival_steps * 0.03, 30.0)
            reward = -10.0 + time_survival_bonus
            terminated = True
            return obs, reward, terminated, truncated, info

        if state_code == 0:
            self.survival_steps += 1
            if self.in_menu:
                reward += 5.0
                self.in_menu = False
                self.steps_in_menu = 0
                self.last_hp = cur_hp
                self.last_xp = cur_xp
                self.last_enemy_count = enemy_count
                self.last_pickup_count = pickup_count
                self.last_gem_dist = None
            else:
                reward += min(0.08 + (self.survival_steps * 0.0002), 0.35)
                
                if aim_act == best_aim:
                    reward += 0.12

                if enemy_count < self.last_enemy_count:
                    killed = self.last_enemy_count - enemy_count
                    reward += 1.0 * min(killed, 4)
                self.last_enemy_count = enemy_count

                if lowest_enemy_y < -7.5:
                    reward -= 0.30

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

                nearest_enemy_dist = math.hypot(e1_dx, e1_dy)
                if nearest_enemy_dist < 1.2:
                    reward -= 0.35

                # Штраф за нахождение в опасной близости от вражеских стрел/угроз (в пределах кружка героя ~1.4 юнита)
                nearest_proj_dist = math.hypot(float(raw.item(20)), float(raw.item(21)))
                if nearest_proj_dist < 1.4:
                    reward -= 0.45 * ((1.4 - nearest_proj_dist) / 1.4)

                if cur_hp < self.last_hp:
                    reward -= 2.0
                self.last_hp = cur_hp
        else:
            self.last_gem_dist = None
            if not self.in_menu:
                reward += 2.0
                self.in_menu = True
                self.steps_in_menu = 1
            else:
                self.steps_in_menu += 1
                reward -= min(0.05 * (self.steps_in_menu / 10.0), 1.0)
                if self.steps_in_menu >= self.max_steps_in_menu:
                    reward -= 10.0
                    truncated = True

        return obs, reward, terminated, truncated, info

    def reset(self, seed=None, options=None):
        super().reset(seed=seed)
        self.steps_in_menu = 0
        self.survival_steps = 0
        self.in_menu = False
        self.on_base = False
        self.last_gem_dist = None
        self.last_aim_sector = -1
        self.last_frozen_state = None
        self.frozen_ticks = 0

        # Ждём 5 секунд перед нажатием "Повторить", чтобы пользователь успел нажать "На базу"
        wait_start = time.time()
        while time.time() - wait_start < 5.0:
            self._update_human_mode_state()
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
            time.sleep(0.1)

        if not self.human_mode:
            self._send_to_plugin(active=True, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=99)
            time.sleep(0.4)
            self._send_to_plugin(active=True, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=0)
            time.sleep(0.4)
            self._send_to_plugin(active=True, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=1)
            time.sleep(0.8)

        self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
        raw = self._read_raw_from_plugin()
        self.last_hp = float(raw.item(1))
        self.last_xp = float(raw.item(3))
        self.last_enemy_count = int(raw.item(16))
        self.last_pickup_count = int(raw.item(19))
        return self._normalize_obs(raw), {}
