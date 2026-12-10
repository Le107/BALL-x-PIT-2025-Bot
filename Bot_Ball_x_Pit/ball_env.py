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

class CardEvaluator:
    RESOURCE_CARDS = {
        "icon_gold_bag",
        "icon_wheat_pile",
        "icon_wood_pile",
        "icon_stone_pile",
    }

    def __init__(self, filepath="models/card_stats.json"):
        self.filepath = filepath
        self.stats = {
            "upgrades": {},
            "evolutions": {},
            "combos": {},
            "resources": {}
        }
        self.load()

    def _is_resource_card(self, card_id: str) -> bool:
        if not card_id:
            return False
        clean = card_id.replace("evo:", "").replace("combo:", "").replace("[sel]", "").strip()
        return clean in self.RESOURCE_CARDS or any(res in clean for res in self.RESOURCE_CARDS)

    def _get_category(self, card_id: str) -> str:
        if card_id.startswith("evo:"):
            return "evolutions"
        if card_id.startswith("combo:"):
            return "combos"
        if self._is_resource_card(card_id):
            return "resources"
        return "upgrades"

    def _is_valid_card_id(self, card_id: str) -> bool:
        if not card_id:
            return False
        clean = card_id.replace("evo:", "").replace("combo:", "").replace("[sel]", "").strip()
        if not clean or clean.startswith("LevelUpBtn") or clean.startswith("EvoSelectBtn") or clean.startswith("ComboSelectBtn"):
            return False
        return True

    def load(self):
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if "upgrades" in data and "evolutions" in data and "combos" in data:
                    for cat in ("upgrades", "evolutions", "combos", "resources"):
                        for k, v in data.get(cat, {}).items():
                            if self._is_valid_card_id(k):
                                real_cat = self._get_category(k)
                                self.stats[real_cat][k] = v
                else:
                    for cid, entry in data.items():
                        if self._is_valid_card_id(cid):
                            cat = self._get_category(cid)
                            self.stats[cat][cid] = entry
                self._normalize_picks()
                self.save()
            except Exception:
                self.stats = {"upgrades": {}, "evolutions": {}, "combos": {}, "resources": {}}

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.filepath), exist_ok=True)
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump(self.stats, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
            
    def _normalize_picks(self):
        """Убавляет picks во всех категориях так, чтобы минимальное значение было равно 1 (если оно >= 2)."""
        changed = False
        for cat in ("upgrades", "evolutions", "combos", "resources"):
            cat_dict = self.stats.get(cat, {})
            if not cat_dict:
                continue

            picks_list = [
                data.get("picks", 0)
                for data in cat_dict.values()
                if data.get("picks", 0) > 0
            ]
            if not picks_list:
                continue

            min_picks = min(picks_list)
            if min_picks >= 2:
                shift = min_picks - 1
                for data in cat_dict.values():
                    old_picks = data.get("picks", 0)
                    if old_picks > shift:
                        avg = data.get("avg_reward", 0.0)
                        new_picks = old_picks - shift
                        data["picks"] = new_picks
                        data["total_reward"] = avg * new_picks
                changed = True
                print(f"[НОРМАЛИЗАЦИЯ PICKS | {cat.upper()}] Убавлено на -{shift} (минимум теперь 1)")
        return changed

    def _get_top5_for_category(self, category: str) -> list[str]:
        """Возвращает топ-5 проверенных (picks >= 2) сильных вариантов строго внутри указанной категории."""
        cat_dict = self.stats.get(category, {})
        tested = [
            (card_id, data.get("avg_reward", 0.0))
            for card_id, data in cat_dict.items()
            if data.get("picks", 0) >= 2 and data.get("avg_reward", 0.0) > 0.0
        ]
        tested.sort(key=lambda x: x[1], reverse=True)
        return [card_id for card_id, _ in tested[:5]]

    def _make_combo_pair_key(self, ball_a: str, ball_b: str) -> str:
        clean_a = ball_a.replace("combo:", "").replace("[sel]", "")
        clean_b = ball_b.replace("combo:", "").replace("[sel]", "")
        pair = "+".join(sorted([clean_a, clean_b]))
        return f"combo:{pair}"

    def _choose_combo_pair_index(self, options: list[str]) -> int:
        selected_idx = -1
        for idx, opt in enumerate(options):
            if "[sel]" in opt:
                selected_idx = idx
                break

        cat_dict = self.stats.setdefault("combos", {})
        top5 = self._get_top5_for_category("combos")

        candidate_pairs = []
        if selected_idx != -1:
            first_ball = options[selected_idx]
            for idx, second_ball in enumerate(options):
                if idx != selected_idx and second_ball:
                    pair_key = self._make_combo_pair_key(first_ball, second_ball)
                    candidate_pairs.append((pair_key, idx))
        else:
            for i in range(len(options)):
                for j in range(i + 1, len(options)):
                    if options[i] and options[j]:
                        pair_key = self._make_combo_pair_key(options[i], options[j])
                        candidate_pairs.append((pair_key, i))

        if not candidate_pairs:
            return 0

        if top5:
            best_top_click = -1
            best_rank = len(top5)
            best_pair_name = ""
            for pair_key, click_idx in candidate_pairs:
                if pair_key in top5:
                    rank = top5.index(pair_key)
                    if rank < best_rank:
                        best_rank = rank
                        best_top_click = click_idx
                        best_pair_name = pair_key
            if best_top_click != -1:
                print(f"[ТОП-5 СЛИЯНИЕ] Собираем пару #{best_rank + 1}: {best_pair_name} (клик слот {best_top_click})")
                return best_top_click

        best_click_idx = candidate_pairs[0][1]
        best_pair_name = candidate_pairs[0][0]
        min_picks = float("inf")

        for pair_key, click_idx in candidate_pairs:
            picks = cat_dict.get(pair_key, {}).get("picks", 0)
            if picks < min_picks:
                min_picks = picks
                best_click_idx = click_idx
                best_pair_name = pair_key

        if min_picks == 0:
            print(f"[НОВОЕ СЛИЯНИЕ] Пробуем новую пару: {best_pair_name} (клик слот {best_click_idx})")
        else:
            print(f"[СЛИЯНИЕ ПО PICKS] Пара {best_pair_name} (picks={min_picks}, клик слот {best_click_idx})")
        return best_click_idx

    def choose_card_index(self, options: list[str], picked_in_run=None) -> int:
        if not options:
            return 0

        if options[0].startswith("combo:"):
            return self._choose_combo_pair_index(options)

        non_resource_indices = [
            idx for idx, cid in enumerate(options)
            if cid and not self._is_resource_card(cid)
        ]

        # Если на экране только ресурсы — равномерно выбираем ресурс с наименьшим picks из блока "resources"
        if not non_resource_indices:
            res_dict = self.stats.setdefault("resources", {})
            best_res_idx = 0
            min_res_picks = float("inf")
            for idx, card_id in enumerate(options):
                if not card_id:
                    continue
                picks = res_dict.get(card_id, {}).get("picks", 0)
                if picks < min_res_picks:
                    min_res_picks = picks
                    best_res_idx = idx
            chosen_res = options[best_res_idx]
            print(f"[РЕСУРС ПО PICKS] {chosen_res} (picks={min_res_picks}, слот {best_res_idx})")
            return best_res_idx

        picked_set = set(picked_in_run) if picked_in_run else set()
        category = self._get_category(options[non_resource_indices[0]])
        cat_dict = self.stats.setdefault(category, {})
        top5 = self._get_top5_for_category(category)

        # 1. Приоритет №1: проверенный Топ-5 (не ресурс), который ЕЩЁ НЕ БРАЛИ в этом забеге
        if top5:
            best_top_idx = -1
            best_rank = len(top5)
            for idx in non_resource_indices:
                card_id = options[idx]
                if card_id in top5 and card_id not in picked_set:
                    rank = top5.index(card_id)
                    if rank < best_rank:
                        best_rank = rank
                        best_top_idx = idx

            if best_top_idx != -1:
                chosen_id = options[best_top_idx]
                print(f"[ТОП-5 | {category.upper()}] Выбираем #{best_rank + 1}: {chosen_id} (слот {best_top_idx})")
                return best_top_idx

        # 2. Приоритет №2: наименьшее количество 'picks' среди не-ресурсов, ещё не взятых в этом забеге
        best_idx = -1
        min_picks = float("inf")

        for idx in non_resource_indices:
            card_id = options[idx]
            if card_id in picked_set:
                continue
            picks = cat_dict.get(card_id, {}).get("picks", 0)
            if picks < min_picks:
                min_picks = picks
                best_idx = idx

        if best_idx != -1:
            chosen_id = options[best_idx]
            if min_picks == 0:
                print(f"[НОВОЕ | {category.upper()}] Пробуем впервые: {chosen_id} (слот {best_idx})")
            else:
                print(f"[ПО PICKS | {category.upper()}] Вариант {chosen_id} (picks={min_picks}, слот {best_idx})")
            return best_idx

        # 3. Запасной вариант среди не-ресурсов
        if top5:
            best_fallback_idx = -1
            best_rank = len(top5)
            for idx in non_resource_indices:
                card_id = options[idx]
                if card_id in top5:
                    rank = top5.index(card_id)
                    if rank < best_rank:
                        best_rank = rank
                        best_fallback_idx = idx
            if best_fallback_idx != -1:
                chosen_id = options[best_fallback_idx]
                print(f"[ПОВТОР ТОП-5 | {category.upper()}] Нет новых вариантов, берём #{best_rank + 1}: {chosen_id} (слот {best_fallback_idx})")
                return best_fallback_idx

        return non_resource_indices[0]

    def on_card_picked(self, card_id: str, current_episode_reward: float = 0.0) -> float:
        if not self._is_valid_card_id(card_id):
            return 0.0

        category = self._get_category(card_id)
        cat_dict = self.stats.setdefault(category, {})

        instant_bonus = 0.0
        if category != "resources":
            top5 = self._get_top5_for_category(category)
            if card_id in top5:
                rank = top5.index(card_id)
                instant_bonus = 3.0 - (rank * 0.35)
                print(f"[БОНУС ТОП-5 | {category.upper()}] #{rank + 1}: {card_id} (+{instant_bonus:.2f} к награде)")

        entry = cat_dict.setdefault(card_id, {"picks": 0, "total_reward": 0.0, "avg_reward": 0.0})
        entry["picks"] += 1
        entry["total_reward"] += float(current_episode_reward)
        entry["avg_reward"] = entry["total_reward"] / max(entry["picks"], 1)
        self.save()
        return instant_bonus

    def record_episode_result(self, picked_cards_rewards: dict[str, float], net_episode_reward: float):
        """
        В конце забега доначисляет оставшийся прирост награды (net_episode_reward - уже записанное при выборе)
        и пересчитывает avg_reward.
        """
        if not picked_cards_rewards:
            return

        updated_count = 0
        for card_id, recorded_at_pick in picked_cards_rewards.items():
            if not self._is_valid_card_id(card_id):
                continue
            category = self._get_category(card_id)
            cat_dict = self.stats.setdefault(category, {})
            entry = cat_dict.setdefault(card_id, {"picks": 1, "total_reward": 0.0, "avg_reward": 0.0})

            delta_reward = float(net_episode_reward) - float(recorded_at_pick)
            entry["total_reward"] += delta_reward
            entry["avg_reward"] = entry["total_reward"] / max(entry["picks"], 1)
            updated_count += 1

        self._normalize_picks()
        self.save()
        print(f"[ОЦЕНКА БИЛДА] Забег завершён (счёт: {net_episode_reward:+.1f}). Обновлено записей: {updated_count}")

    def get_build_rating_norm(self, picked_cards: list[str]) -> float:
        if not picked_cards:
            return 0.0
        scores = []
        for cid in picked_cards:
            cat = self._get_category(cid)
            if cat == "resources":
                continue
            if cid in self.stats.get(cat, {}):
                scores.append(self.stats[cat][cid]["avg_reward"])
        if not scores:
            return 0.0
        return float(np.clip(np.mean(scores) / 100.0, -1.0, 1.0))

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
        # [0] move_x, [1] move_y — вектор движения
        # [2] aim_x,  [3] aim_y  — вектор направления выстрела
        self.action_space = spaces.Box(low=-1.0, high=1.0, shape=(4,), dtype=np.float32)
        
        # 27 нормализованных признаков (добавлен рейтинг текущего билда)
        self.observation_space = spaces.Box(low=-1.5, high=1.5, shape=(27,), dtype=np.float32)

        self.mmf = mmap.mmap(-1, 1024, tagname="BallXPitBotMem")
        self.raw_data = np.zeros(30, dtype=np.float32)

        self.card_evaluator = CardEvaluator()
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
        self.aim_tick = 0
        self.last_aim_vec = (0.0, 1.0)
        self.last_frozen_state = None
        self.frozen_ticks = 0

        self.smooth_move_x = 0.0
        self.smooth_move_y = 0.0
        self.prev_move_x = 0.0
        self.prev_move_y = 0.0

        self.last_damage_time = time.time()
        self.last_recall_time = 0.0
        self.next_card_choose_time = 0.0

        self.human_mode = False
        self.bot_acting = False
        self.last_human_input_time = 0.0
        self.human_timeout = 2.0
        self.last_click = None

        self.mouse_listener = mouse.Listener(on_click=self._on_mouse_click)
        self.mouse_listener.start()
        self.kb_listener = pynput_kb.Listener(on_press=self._on_key_press)
        self.kb_listener.start()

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
        if self.bot_acting or self.in_menu or self.on_base:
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

        aim_x = float(self.raw_data.item(28))
        aim_y = float(self.raw_data.item(29))
        if self.last_click is not None:
            cx, cy = self.last_click
            self.last_click = None
            left, top, w, h = get_game_client_rect()
            rel_x = (cx - left) / max(w, 1)
            rel_y = (cy - top) / max(h, 1)
            # Переводим экранный клик в мировые координаты ямы и берём направление от игрока
            world_x = (rel_x - 0.500) / (0.195 / 7.1)
            world_y = 8.8 - ((rel_y - 0.060) / (0.790 / 18.6))
            px = float(self.raw_data.item(5))
            py = float(self.raw_data.item(6))
            dx = world_x - px
            dy = world_y - py
            d_len = math.hypot(dx, dy)
            if d_len > 0.01:
                aim_x = dx / d_len
                aim_y = dy / d_len

        return np.array([move_x, move_y, aim_x, aim_y], dtype=np.float32)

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
                picked = parts[0].replace('picked:', '', 1) if parts else ""
                options = [p for p in parts[1:] if p]
                return picked, options
        except Exception:
            pass
        return "", []

    def _normalize_obs(self, raw: np.ndarray) -> np.ndarray:
        hp_ratio = float(np.clip(raw.item(1) / max(raw.item(2), 1.0), 0.0, 1.0))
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

        # 4 ближайшие угрозы (снаряды, лучи, зоны)
        p1x, p1y = norm_vec(raw.item(20), raw.item(21))
        p2x, p2y = norm_vec(raw.item(22), raw.item(23))
        p3x, p3y = norm_vec(raw.item(24), raw.item(25))
        p4x, p4y = norm_vec(raw.item(26), raw.item(27))

        # Нормализованный вектор лучшего выстрела от плагина
        b_vx = float(raw.item(28))
        b_vy = float(raw.item(29))
        b_len = math.hypot(b_vx, b_vy)
        if b_len > 0.001:
            best_aim_vx = float(np.clip(b_vx / b_len, -1.0, 1.0))
            best_aim_vy = float(np.clip(b_vy / b_len, -1.0, 1.0))
        else:
            best_aim_vx, best_aim_vy = 0.0, 1.0

        build_rating = self.card_evaluator.get_build_rating_norm(list(self.episode_picked_cards.keys()))

        return np.array((
            hp_ratio, xp_ratio, px_norm, py_norm,
            has_gem, gem_dir_x, gem_dir_y, gem_dist_norm,
            e1x, e1y, e2x, e2y, e3x, e3y,
            low_ex_norm, low_ey_norm,
            p1x, p1y, p2x, p2y, p3x, p3y, p4x, p4y,
            best_aim_vx, best_aim_vy, build_rating
        ), dtype=np.float32)

    def _aim_by_vector(self, aim_x: float, aim_y: float, px: float, py: float, force_click: bool = False):
        """Наводит прицел по вектору (aim_x, aim_y) в рабочем верхнем секторе (выше пунктирной линии)"""
        vec_len = math.hypot(aim_x, aim_y)
        if vec_len < 0.05:
            dir_x, dir_y = 0.0, 1.0
        else:
            dir_x, dir_y = aim_x / vec_len, aim_y / vec_len

        # Зажимаем минимальный угол выстрела (sin(11.5°) ≈ 0.20), ниже которого игра не стреляет
        min_aim_y = 0.20
        if dir_y < min_aim_y:
            sign_x = 1.0 if dir_x >= 0.0 else -1.0
            dir_x = sign_x * math.sqrt(1.0 - min_aim_y * min_aim_y)
            dir_y = min_aim_y

        self.aim_tick += 1
        cos_diff = dir_x * self.last_aim_vec[0] + dir_y * self.last_aim_vec[1]
        if not force_click and self.aim_tick % 2 != 0 and cos_diff > 0.995:
            return
        self.last_aim_vec = (dir_x, dir_y)

        # Строим точку прицела на расстоянии 4.2 юнита от героя по вектору (dir_x, dir_y)
        # и зажимаем её строго внутри стен боевой ямы (по горизонтали и вертикали)
        aim_radius = 4.2
        target_wx = float(np.clip(px + dir_x * aim_radius, -7.0, 7.0))
        target_wy = float(np.clip(py + dir_y * aim_radius, -9.2, 8.8))

        # Перевод мировых координат ямы в относительные экранные [0..1]
        aim_rx = float(np.clip(0.500 + target_wx * (0.195 / 7.1), 0.305, 0.695))
        aim_ry = float(np.clip(0.060 + (8.8 - target_wy) * (0.790 / 18.6), 0.060, 0.850))

        self.bot_acting = True
        try:
            pydirectinput.moveTo(*self._to_screen(aim_rx, aim_ry))
            pydirectinput.click()
            time.sleep(0.015)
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
        
        card_pick_bonus = 0.0
        
        if self.human_mode:
            recorded_action = self._get_human_action()
            info["human_action"] = recorded_action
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
            picked_name, card_options = self._read_cards_from_plugin()
            if picked_name and picked_name != self.last_seen_picked_name:
                self.last_seen_picked_name = picked_name
                if picked_name not in self.episode_picked_cards:
                    self.episode_picked_cards[picked_name] = self.episode_net_reward
                card_pick_bonus = self.card_evaluator.on_card_picked(picked_name, self.episode_net_reward)

            if current_state_code == 1:
                now_ui = time.time()
                if now_ui >= self.next_card_choose_time:
                    if card_options:
                        ui_btn_to_press = self.card_evaluator.choose_card_index(
                            card_options, self.episode_picked_cards
                        )
                        is_long_anim = card_options[0].startswith(("evo:", "combo:"))
                        self.next_card_choose_time = now_ui + (1.0 if is_long_anim else 0.70)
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

            if current_state_code == 0:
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
        obs = self._normalize_obs(raw)

        state_code = int(raw.item(0))
        cur_hp = float(raw.item(1))
        state_code = int(raw.item(0))
        cur_hp = float(raw.item(1))
        max_hp = max(float(raw.item(2)), 1.0)
        cur_xp = float(raw.item(3))
        cur_xp = float(raw.item(3))
        py_cur = float(raw.item(6))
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
        best_aim_vx = float(raw.item(28))
        best_aim_vy = float(raw.item(29))

        reward = 0.0
        terminated = False
        truncated = False

        if state_code == 2:
            self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
            time_survival_bonus = min(self.survival_steps * 0.03, 30.0)
            reward = -10.0 + time_survival_bonus
            self.card_evaluator.record_episode_result(self.episode_picked_cards, self.episode_net_reward + reward)
            terminated = True
            return obs, reward, terminated, truncated, info

        if state_code == 0:
            self.survival_steps += 1
            if self.in_menu:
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
            else:
                reward += min(0.08 + (self.survival_steps * 0.0002), 0.35)

                jerk = math.hypot(move_x - self.prev_move_x, move_y - self.prev_move_y)
                if jerk > 0.6:
                    reward -= 0.08 * (jerk - 0.6)
                self.prev_move_x = move_x
                self.prev_move_y = move_y

                # Награда за совпадение направления выстрела с оптимальным вектором (косинусное сходство)
                aim_len = math.hypot(aim_x, aim_y)
                if aim_len > 0.05:
                    cos_sim = (aim_x / aim_len) * best_aim_vx + (aim_y / aim_len) * best_aim_vy
                    if cos_sim > 0.85:
                        reward += 0.14 * cos_sim

                if enemy_count < self.last_enemy_count or cur_xp > self.last_xp:
                    self.last_damage_time = time.time()

                now = time.time()
                if enemy_count > 0 and (now - self.last_damage_time) >= 10.0 and (now - self.last_recall_time) >= 5.0:
                    print("\n[ТАКТИК] 10 секунд без урона по врагам — нажимаем ПКМ для отзыва шаров!")
                    click_right_mouse_button()
                    self.last_recall_time = now
                    self.last_damage_time = now

                if enemy_count < self.last_enemy_count:
                    killed = self.last_enemy_count - enemy_count
                    reward += 1.0 * min(killed, 4)
                self.last_enemy_count = enemy_count

                # Штраф, если хотя бы один враг опустился ниже героя (у героя за спиной)
                enemy_below_player = (enemy_count > 0 and lowest_enemy_y < py_cur)
                if enemy_below_player:
                    depth_below = min((py_cur - lowest_enemy_y) / 10.0, 1.0)
                    reward -= (0.30 + 0.50 * depth_below)

                # Зеркальный контроль поля: штраф, если враг ниже середины, и бонус, если все враги высоко
                enemy_past_midfield = (lowest_enemy_y < 0.0)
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

                nearest_enemy_dist = math.hypot(e1_dx, e1_dy)
                if not enemy_past_midfield and nearest_enemy_dist < 1.2:
                    reward -= 0.35

                nearest_proj_dist = math.hypot(p1_dx, p1_dy)
                if nearest_proj_dist < 1.5:
                    reward -= 0.50 * ((1.5 - nearest_proj_dist) / 1.5)

                # Зеркальный контроль здоровья: штраф за урон и награда за лечение
                # Масштабированный контроль здоровья: пропорционально доле от max_hp
                hp_diff = cur_hp - self.last_hp
                if hp_diff < -0.01:
                    loss_ratio = (-hp_diff) / max_hp
                    reward -= float(np.clip(loss_ratio * 15.0, 0.5, 6.0))
                elif hp_diff > 0.01:
                    heal_ratio = hp_diff / max_hp
                    reward += float(np.clip(heal_ratio * 11.0, 0.25, 4.5))
                self.last_hp = cur_hp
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
        return obs, reward, terminated, truncated, info

    def reset(self, seed=None, options=None):
        super().reset(seed=seed)
        self.steps_in_menu = 0
        self.survival_steps = 0
        self.in_menu = False
        self.on_base = False
        self.last_gem_dist = None
        self.last_aim_vec = (0.0, 1.0)
        self.last_frozen_state = None
        self.frozen_ticks = 0

        self.smooth_move_x = 0.0
        self.smooth_move_y = 0.0
        self.prev_move_x = 0.0
        self.prev_move_y = 0.0

        self.last_damage_time = time.time()
        self.last_recall_time = 0.0
        self.next_card_choose_time = 0.0

        self.episode_picked_cards = {}
        self.episode_net_reward = 0.0

        # Отключаем перехват управления и ждём, пока игрок не выйдет с базы в новый бой
        self._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
        time.sleep(0.2)

        raw = self._read_raw_from_plugin()
        if int(raw.item(0)) == 3:
            self.on_base = True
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
        self.last_enemy_count = int(raw.item(16))
        self.last_pickup_count = int(raw.item(19))
        return self._normalize_obs(raw), {}
