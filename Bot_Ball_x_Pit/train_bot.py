import os
import time
import math
import keyboard
import pydirectinput
import torch
import torch.nn.functional as F
import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv, VecFrameStack
from stable_baselines3.common.callbacks import CheckpointCallback, BaseCallback, CallbackList
from ball_env import BallXPitEnv

pydirectinput.PAUSE = 0
pydirectinput.FAILSAFE = False

def compute_smart_autopilot_action(obs_vec: np.ndarray):
    """
    Возвращает кортеж (move_action, aim_cell):
    1. Движение: многофакторное уклонение с оценкой безопасных направлений (коридоров) + сбор самоцветов.
    2. Прицеливание: лучший квадрат сетки (0..109) с учётом рикошетов.
    """
    latest = obs_vec[-21:]
    px_norm = float(latest.item(2))
    py_norm = float(latest.item(3))
    has_gem = float(latest.item(4)) > 0.5
    gem_dir_x = float(latest.item(5))
    gem_dir_y = float(latest.item(6))

    # Собираем список всех активных угроз (снаряды и ближайшие враги)
    threats = []
    # Снаряды / зоны (высокий радиус реакции и вес)
    for idx_x, idx_y, radius, weight in ((16, 17, 0.24, 8.0), (18, 19, 0.22, 6.5)):
        tx, ty = float(latest.item(idx_x)), float(latest.item(idx_y))
        dist = math.hypot(tx, ty)
        if 0.001 < dist < radius:
            threats.append((tx, ty, dist, radius, weight, True))

    # Враги (средний приоритет)
    for idx_x, idx_y, radius, weight in ((8, 9, 0.45, 4.5), (10, 11, 0.40, 3.0), (12, 13, 0.35, 2.0)):
        ex, ey = float(latest.item(idx_x)), float(latest.item(idx_y))
        dist = math.hypot(ex, ey)
        if 0.001 < dist < radius:
            threats.append((ex, ey, dist, radius, weight, False))

    in_danger = any(t[5] for t in threats)  # Есть ли рядом снаряд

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

    # Если рядом снаряд — снижаем жадность к самоцветам, чтобы не лезть под пули
    if in_danger:
        goal_vx *= 0.25
        goal_vy *= 0.25

    # 2. Оценка 8 возможных направлений движения (и стояния на месте)
    # Выбираем направление с минимальным риском столкновения и максимальной пользой
    directions = [
        (0, 0.0, 0.0),      # Стоять
        (1, -1.0, 0.0),     # Влево
        (2, 1.0, 0.0),      # Вправо
        (3, 0.0, 1.0),      # Вверх
        (4, 0.0, -1.0),     # Вниз
        (5, -0.707, 0.707), # Влево-вверх
        (6, 0.707, 0.707),  # Вправо-вверх
        (7, -0.707, -0.707),# Влево-вниз
        (8, 0.707, -0.707)  # Вправо-вниз
    ]

    best_move = 0
    best_score = -1e9
    step_sim = 0.08  # Прогноз смещения героя на ближайший тик

    for move_id, dx, dy in directions:
        next_x = px_norm + dx * step_sim
        next_y = py_norm + dy * step_sim

        # Жёсткий штраф за выход за пределы арены
        if next_x < -0.96 or next_x > 0.96 or next_y > 0.15 or next_y < -0.98:
            continue

        # Полезность от движения к цели (самоцвету / центру)
        score = (dx * goal_vx + dy * goal_vy) * 1.5

        # Штраф за приближение к любой угрозе в новой точке
        for tx, ty, cur_dist, radius, weight, is_proj in threats:
            # Вектор от новой позиции героя к угрозе
            new_tx = tx - dx * step_sim
            new_ty = ty - dy * step_sim
            new_dist = math.hypot(new_tx, new_ty)

            if new_dist < radius:
                # Квадратичный рост опасности при сближении
                danger = ((radius - new_dist) / radius) ** 2
                score -= danger * weight * 10.0

                # Дополнительный штраф, если шаг ведёт навстречу снаряду
                if is_proj and new_dist < cur_dist:
                    score -= weight * 3.0

        # Небольшой бонус за сохранение позиции, если угроз вообще нет и цель рядом
        if move_id == 0 and not threats:
            score += 0.2

        if score > best_score:
            best_score = score
            best_move = move_id

    # 3. Восстанавливаем оптимальный квадрат сетки (0..109) из нормализованного сигнала
    best_aim_cell = int(round(float(latest.item(20)) * 54.5 + 54.5))
    best_aim_cell = max(0, min(109, best_aim_cell))

    return (best_move, best_aim_cell)


class CyclicGuidanceCallback(BaseCallback):
    def __init__(self, phase_duration=10.0, verbose=1):
        super().__init__(verbose)
        self.recorded_obs = []
        self.recorded_actions = []
        self.phase_duration = phase_duration
        self.last_phase_is_autopilot = None

    def _on_step(self) -> bool:
        base_env = self.training_env.envs.__getitem__(0)
        if getattr(base_env, "on_base", False):
            base_env.override_action = None
            return True

        cycle_pos = time.time() % (self.phase_duration * 2.0)
        is_autopilot_phase = cycle_pos < self.phase_duration

        if is_autopilot_phase != self.last_phase_is_autopilot:
            self.last_phase_is_autopilot = is_autopilot_phase
            if self.verbose > 0:
                mode_name = "АВТОПИЛОТ-УЧИТЕЛЬ (сетка 11x10 + рикошеты)" if is_autopilot_phase else "НЕЙРОСЕТЬ (управляет сама)"
                print(f"[ЦИКЛ 10с/10с] Фаза: {mode_name}")

        infos = self.locals.get("infos", ())

        if len(infos) > 0:
            info = infos.__getitem__(0)
            last_obs = self.model._last_obs

            if info.get("human_mode", False):
                base_env.override_action = None
                human_act = info.get("human_action")
                if human_act is not None and last_obs is not None:
                    single_obs = last_obs.__getitem__(0).copy()
                    for _ in range(3):
                        self.recorded_obs.append(single_obs)
                        self.recorded_actions.append(human_act)

            elif is_autopilot_phase and last_obs is not None:
                single_obs = last_obs.__getitem__(0).copy()
                smart_act = compute_smart_autopilot_action(single_obs)
                base_env.override_action = smart_act
                self.recorded_obs.append(single_obs)
                self.recorded_actions.append(smart_act)

            else:
                base_env.override_action = None

            if len(self.recorded_actions) >= 64:
                self._train_on_guided_data()

        return True

    def _train_on_guided_data(self):
        obs_tensor, _ = self.model.policy.obs_to_tensor(np.array(self.recorded_obs, dtype=np.float32))
        act_arr = np.array(self.recorded_actions, dtype=np.int64)
        move_tensor = torch.as_tensor(act_arr[:, 0], dtype=torch.long, device=self.model.device)
        aim_tensor = torch.as_tensor(act_arr[:, 1], dtype=torch.long, device=self.model.device)

        self.model.policy.train()
        for _ in range(3):
            distribution = self.model.policy.get_distribution(obs_tensor)
            # У MultiDiscrete два распределения: 0 — движение (9), 1 — квадрат сетки (110)
            logits_move = distribution.distribution.__getitem__(0).logits
            logits_aim = distribution.distribution.__getitem__(1).logits
            loss = F.cross_entropy(logits_move, move_tensor) + F.cross_entropy(logits_aim, aim_tensor)

            self.model.policy.optimizer.zero_grad()
            loss.backward()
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


os.makedirs("models", exist_ok=True)
os.makedirs("logs", exist_ok=True)

MODEL_PATH = "models/ball_x_pit_ricochet_saved"

print("Запуск через 3 секунды! Убедитесь, что игра запущена с плагином BepInEx...")
time.sleep(3)

env = DummyVecEnv(list((lambda: BallXPitEnv(),)))
env = VecFrameStack(env, n_stack=4)

checkpoint_callback = CheckpointCallback(
    save_freq=10000,
    save_path="./models/",
    name_prefix="ball_x_pit_ricochet"
)
stop_callback = StopOnKeyCallback(stop_key="f12")
cyclic_callback = CyclicGuidanceCallback(phase_duration=10.0)
callbacks = CallbackList(list((checkpoint_callback, stop_callback, cyclic_callback)))

if os.path.exists(MODEL_PATH + ".zip"):
    print(f"[ИНФО] Загружаем модель {MODEL_PATH}.zip для продолжения обучения...")
    model = PPO.load(MODEL_PATH, env=env, tensorboard_log="./logs/")
else:
    print("[ИНФО] Создаём новую нейросеть (MultiDiscrete: Движение + Сетка 11x10)...")
    model = PPO(
        "MlpPolicy",
        env,
        verbose=1,
        tensorboard_log="./logs/",
        learning_rate=0.0003,
        n_steps=2048,
        batch_size=128,
        ent_coef=0.005
    )

print("\n=== ЦИКЛИЧЕСКОЕ ОБУЧЕНИЕ (10 СЕК АВТОПИЛОТ-СЕТКА / 10 СЕК НЕЙРОСЕТЬ) ===")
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
