import os
import shutil
import time
import math
import keyboard
import pydirectinput
import torch
import torch.nn.functional as F
import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv, VecFrameStack
from stable_baselines3.common.callbacks import BaseCallback, CallbackList
from ball_env import BallXPitEnv

pydirectinput.PAUSE = 0
pydirectinput.FAILSAFE = False

_idle_steps = 0

# Предвычисленные 17 вариантов движения: (0, 0) + 16 направлений по кругу с шагом 22.5°
_MOVE_CANDIDATES = [(0.0, 0.0)] + [
    (math.cos(math.radians(deg)), math.sin(math.radians(deg)))
    for deg in range(0, 360, 22)
]

def compute_smart_autopilot_action(obs_vec: np.ndarray) -> np.ndarray:
    """
    Возвращает непрерывный вектор действий [move_x, move_y, aim_x, aim_y, 0.0] в диапазоне [-1.0 .. 1.0]:
    1. Движение: плавный выбор из 16 направлений с учётом 4 угроз, их скоростей и сбора самоцветов.
    2. Прицеливание: непрерывный вектор (best_aim_vx, best_aim_vy) с учётом рикошетов.
    """
    global _idle_steps

    # Текущий кадр (последние 35 признаков) и предыдущий кадр из стека
    latest = obs_vec[-38:]
    prev = obs_vec[-76:-38] if len(obs_vec) >= 76 else latest

    px_norm = float(latest.item(2))
    py_norm = float(latest.item(3))
    has_gem = float(latest.item(4)) > 0.5
    gem_dir_x = float(latest.item(5))
    gem_dir_y = float(latest.item(6))

    d_px = px_norm - float(prev.item(2))
    d_py = py_norm - float(prev.item(3))

    # Собираем активные угрозы: (rel_x, rel_y, vel_x, vel_y, dist, radius, weight, is_proj)
    threats = []

    proj_configs = (
        (16, 17, 0.25, 8.5),
        (18, 19, 0.24, 7.5),
        (20, 21, 0.22, 6.5),
        (22, 23, 0.20, 5.5),
    )
    for idx_x, idx_y, radius, weight in proj_configs:
        tx = float(latest.item(idx_x))
        ty = float(latest.item(idx_y))
        dist = math.hypot(tx, ty)
        if 0.001 < dist < radius:
            ptx = float(prev.item(idx_x))
            pty = float(prev.item(idx_y))
            if 0.001 < math.hypot(ptx, pty) < 0.8 and math.hypot(tx - ptx, ty - pty) < 0.12:
                vx = (tx - ptx) + d_px
                vy = (ty - pty) + d_py
            else:
                vx, vy = 0.0, 0.0
            threats.append((tx, ty, vx, vy, dist, radius, weight, True))

    for idx_x, idx_y, radius, weight in ((8, 9, 0.45, 4.5), (10, 11, 0.40, 3.0), (12, 13, 0.35, 2.0)):
        ex = float(latest.item(idx_x))
        ey = float(latest.item(idx_y))
        dist = math.hypot(ex, ey)
        if 0.001 < dist < radius:
            threats.append((ex, ey, 0.0, 0.0, dist, radius, weight, False))

    in_danger = any(t[7] for t in threats)

    # 1. Базовый вектор цели (самоцвет или возврат в безопасную нижнюю зону)
    goal_vx, goal_vy = 0.0, 0.0
    if has_gem:
        gem_world_y_norm = py_norm + (gem_dir_y * float(latest.item(7)))
        urgency_mult = 2.0 if gem_world_y_norm < -0.65 else 1.0
        goal_vx = gem_dir_x * urgency_mult
        goal_vy = gem_dir_y * urgency_mult
    else:
        goal_vx = (0.0 - px_norm) * 0.7
        goal_vy = (-0.82 - py_norm) * 0.7

    if in_danger:
        goal_vx *= 0.20
        goal_vy *= 0.20

    # 2. Плавный выбор лучшего вектора движения из 17 кандидатов
    best_dx, best_dy = 0.0, 0.0
    best_score = -1e9
    step_sim = 0.08

    for idx, (dx, dy) in enumerate(_MOVE_CANDIDATES):
        next_x = px_norm + dx * step_sim
        next_y = py_norm + dy * step_sim

        # Ограничиваем движение только границами самой арены
        if next_x < -0.96 or next_x > 0.96 or next_y > 0.96 or next_y < -0.98:
            continue

        score = (dx * goal_vx + dy * goal_vy) * 1.5

        for tx, ty, vx, vy, cur_dist, radius, weight, is_proj in threats:
            for future_step, time_mult in ((1.0, 1.0), (2.0, 0.65)):
                fut_tx = (tx + vx * future_step) - dx * step_sim * future_step
                fut_ty = (ty + vy * future_step) - dy * step_sim * future_step
                fut_dist = math.hypot(fut_tx, fut_ty)

                if fut_dist < radius:
                    danger = ((radius - fut_dist) / radius) ** 2
                    score -= danger * weight * 10.0 * time_mult

                    if is_proj and fut_dist < cur_dist:
                        score -= weight * 2.5 * time_mult

        if idx == 0 and not threats:
            score += 0.2

        if score > best_score:
            best_score = score
            best_dx, best_dy = dx, dy

    # 3. Защита от замирания (только для обычных героев, не для Тактика)
    is_tactician = float(latest.item(26)) > 0.5
    if not is_tactician and abs(best_dx) < 0.05 and abs(best_dy) < 0.05:
        _idle_steps += 1
        if _idle_steps > 4:
            best_dx = 0.6 if px_norm < 0.0 else -0.6
            best_dy = 0.0
            _idle_steps = 0
    else:
        _idle_steps = 0

    # 4. Координаты точки прицела в боевой яме (индексы 24 и 25 уже нормированы в [-1.0 .. 1.0])
    aim_x = float(np.clip(latest.item(24), -1.0, 1.0))
    aim_y = float(np.clip(latest.item(25), -1.0, 1.0))

    return np.array([best_dx, best_dy, aim_x, aim_y, 0.0, 0.0], dtype=np.float32)


class CyclicGuidanceCallback(BaseCallback):
    """
    Циклическое обучение с плавным затуханием доли автопилота (Curriculum):
    Автопилот постепенно уступает управление нейросети (от 100% до 20%),
    обучая её непрерывным векторам движения и прицеливания.
    """
    def __init__(self, cycle_duration=60.0, start_ratio=1.00, end_ratio=0.20, decay_steps=150000, verbose=1):
        super().__init__(verbose)
        self.recorded_obs = []
        self.recorded_actions = []
        self.cycle_duration = cycle_duration
        self.start_ratio = start_ratio
        self.end_ratio = end_ratio
        self.decay_steps = max(1, decay_steps)
        self.last_phase_is_autopilot = None

    def _get_current_autopilot_ratio(self) -> float:
        progress = min(1.0, self.num_timesteps / self.decay_steps)
        return self.start_ratio - (self.start_ratio - self.end_ratio) * progress

    def _on_step(self) -> bool:
        base_env = self.training_env.envs[0]
        if getattr(base_env, "on_base", False):
            base_env.override_action = None
            return True

        ratio = self._get_current_autopilot_ratio()
        cycle_pos = time.time() % self.cycle_duration
        is_autopilot_phase = cycle_pos < (self.cycle_duration * ratio)

        if is_autopilot_phase != self.last_phase_is_autopilot:
            self.last_phase_is_autopilot = is_autopilot_phase
            if self.verbose > 0:
                pct = int(round(ratio * 100))
                mode_name = f"АВТОПИЛОТ-УЧИТЕЛЬ (доля {pct}%)" if is_autopilot_phase else f"НЕЙРОСЕТЬ (доля {100 - pct}%)"
                print(f"[ЦИКЛ {int(self.cycle_duration)}с] Фаза: {mode_name}")

        infos = self.locals.get("infos", ())

        if len(infos) > 0:
            info = infos[0]
            last_obs = self.model._last_obs

            if info.get("human_mode", False):
                base_env.override_action = None
                human_act = info.get("human_action")
                if human_act is not None and last_obs is not None:
                    single_obs = last_obs[0].copy()
                    is_menu_obs = float(single_obs[-11]) > 0.5
                    if is_menu_obs:
                        if info.get("human_menu_click", False):
                            for _ in range(8):
                                self.recorded_obs.append(single_obs)
                                self.recorded_actions.append(human_act)
                    else:
                        for _ in range(3):
                            self.recorded_obs.append(single_obs)
                            self.recorded_actions.append(human_act)

            elif is_autopilot_phase and last_obs is not None:
                single_obs = last_obs[0].copy()
                is_menu_obs = float(single_obs[-11]) > 0.5
                is_tac_wait = info.get("tactician_waiting", False)
                if not is_menu_obs and not is_tac_wait:
                    smart_act = compute_smart_autopilot_action(single_obs)
                    base_env.override_action = smart_act
                    self.recorded_obs.append(single_obs)
                    self.recorded_actions.append(smart_act)
                else:
                    base_env.override_action = None

            else:
                base_env.override_action = None

            if len(self.recorded_actions) >= 64:
                self._train_on_guided_data()

        return True

    def _train_on_guided_data(self):
        obs_arr = np.asarray(self.recorded_obs, dtype=np.float32)
        act_arr = np.asarray(self.recorded_actions, dtype=np.float32)

        obs_tensor, _ = self.model.policy.obs_to_tensor(obs_arr)
        target_actions = torch.as_tensor(act_arr, dtype=torch.float32, device=self.model.device)

        self.model.policy.train()
        for _ in range(3):
            distribution = self.model.policy.get_distribution(obs_tensor)
            pred_actions = distribution.distribution.mean
            loss = F.smooth_l1_loss(pred_actions, target_actions)

            self.model.policy.optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(self.model.policy.parameters(), 0.5)
            self.model.policy.optimizer.step()

        self.recorded_obs.clear()
        self.recorded_actions.clear()


class StopOnKeyCallback(BaseCallback):
    def __init__(self, stop_key="f12", verbose=1):
        super().__init__(verbose)
        self.stop_key = stop_key

    def _on_step(self) -> bool:
        if keyboard.is_pressed(self.stop_key):
            if self.verbose > 0:
                print(f"\n[ОСТАНОВКА] Нажата клавиша {self.stop_key.upper()}. Сохраняем прогресс...")
            return False
        return True


class RollingCheckpointCallback(BaseCallback):
    def __init__(self, save_freq: int, save_path: str, name_prefix: str = "ball_x_pit", keep_last: int = 3, verbose: int = 1):
        super().__init__(verbose)
        self.save_freq = save_freq
        self.save_path = save_path
        self.name_prefix = name_prefix
        self.keep_last = keep_last

    def _on_step(self) -> bool:
        if self.n_calls % self.save_freq == 0:
            os.makedirs(self.save_path, exist_ok=True)
            filename = f"{self.name_prefix}_{self.num_timesteps}_steps.zip"
            full_path = os.path.join(self.save_path, filename)
            self.model.save(full_path)

            if self.verbose > 0:
                print(f"\n[ЧЕКПОИНТ] Сохранена модель: {filename}")

            checkpoints = [
                os.path.join(self.save_path, f)
                for f in os.listdir(self.save_path)
                if f.startswith(f"{self.name_prefix}_") and f.endswith("_steps.zip")
            ]
            checkpoints.sort(key=os.path.getmtime)

            while len(checkpoints) > self.keep_last:
                oldest = checkpoints.pop(0)
                try:
                    os.remove(oldest)
                    if self.verbose > 0:
                        print(f"[ОЧИСТКА] Удалён старый чекпоинт: {os.path.basename(oldest)}")
                except OSError:
                    pass

        return True


os.makedirs("models", exist_ok=True)
os.makedirs("logs", exist_ok=True)

MODEL_PATH = "models/ball_x_pit_saved"

print("Запуск через 3 секунды! Убедитесь, что игра запущена с плагином BepInEx (30 float)...")
time.sleep(3)

raw_env = BallXPitEnv()
env = DummyVecEnv([lambda: raw_env])
env = VecFrameStack(env, n_stack=4)

checkpoint_callback = RollingCheckpointCallback(
    save_freq=10000,
    save_path="./models/",
    name_prefix="ball_x_pit",
    keep_last=3
)

stop_callback = StopOnKeyCallback(stop_key="f12")
cyclic_callback = CyclicGuidanceCallback(cycle_duration=60.0, start_ratio=1.0, end_ratio=0.2, decay_steps=150000)
callbacks = CallbackList([checkpoint_callback, stop_callback, cyclic_callback])

model = None
if os.path.exists(MODEL_PATH + ".zip"):
    try:
        print(f"[ИНФО] Загружаем векторную модель {MODEL_PATH}.zip...")
        model = PPO.load(MODEL_PATH, env=env, tensorboard_log="./logs/")
        print("[ИНФО] Модель успешно загружена для продолжения обучения!")
    except ValueError as e:
        backup_path = f"{MODEL_PATH}_backup_{int(time.time())}.zip"
        shutil.move(MODEL_PATH + ".zip", backup_path)
        print(f"[ВНИМАНИЕ] Несовпадение размерностей ({e}). Резервная копия: {backup_path}")

if model is None:
    print("[ИНФО] Создаём новую нейросеть (Box(5): move_x, move_y, aim_x, aim_y, card_choice)...")
    model = PPO(
        "MlpPolicy",
        env,
        verbose=1,
        tensorboard_log="./logs/",
        learning_rate=0.00015,
        n_steps=2048,
        batch_size=128,
        ent_coef=0.005,
        target_kl=0.03,
        policy_kwargs=dict(log_std_init=-1.2)
    )


def save_model_on_base():
    if cyclic_callback.recorded_actions:
        cyclic_callback._train_on_guided_data()
    model.save(MODEL_PATH)
    print(f"\n[СОХРАНЕНИЕ] Возвращение на базу — модель сохранена в {MODEL_PATH}.zip (шаг {model.num_timesteps})")


raw_env.on_return_to_base_callback = save_model_on_base

print("\n=== ЦИКЛИЧЕСКОЕ ОБУЧЕНИЕ (ВЕКТОРНОЕ УПРАВЛЕНИЕ И ПРИЦЕЛИВАНИЕ) ===")
print("  WASD / Мышь — Ручной перехват управления в любой момент")
print("  F12         — Остановить обучение и сохранить модель\n")

try:
    model.learn(
        total_timesteps=200000,
        callback=callbacks,
        reset_num_timesteps=False
    )
finally:
    model.save(MODEL_PATH)
    print(f"Модель успешно сохранена в файл: {MODEL_PATH}.zip")
