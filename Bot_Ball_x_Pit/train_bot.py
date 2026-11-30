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
    1. Движение: уклонение от стрел, лазеров, атак боссов и врагов + сбор нижних самоцветов (7, 9 и 11 колонок).
    2. Прицеливание: лучший квадрат сетки (0..109) с учётом рикошетов через самого нижнего врага!
    """
    latest = obs_vec[-21:]
    px_norm = float(latest.item(2))
    py_norm = float(latest.item(3))
    has_gem = float(latest.item(4)) > 0.5
    gem_dir_x = float(latest.item(5))
    gem_dir_y = float(latest.item(6))

    # 1. Вектор притяжения к безопасному нижнему самоцвету
    vx, vy = 0.0, 0.0
    if has_gem:
        gem_world_y_norm = py_norm + (gem_dir_y * float(latest.item(7)))
        urgency_mult = 2.2 if gem_world_y_norm < -0.65 else 1.1
        vx += gem_dir_x * urgency_mult
        vy += gem_dir_y * urgency_mult
    else:
        vx += (0.0 - px_norm) * 0.7
        vy += (-0.82 - py_norm) * 0.7

    # 2. Отталкивание от 3 ближайших врагов
    for idx_x, idx_y, weight in ((8, 9, 4.5), (10, 11, 2.8), (12, 13, 1.8)):
        ex = float(latest.item(idx_x))
        ey = float(latest.item(idx_y))
        dist = math.hypot(ex, ey)
        if 0.001 < dist < 0.40:
            urgency = ((0.40 - dist) / 0.40) ** 1.3
            push = urgency * weight
            vx -= (ex / dist) * push
            vy -= (ey / dist) * push
            
    # 3. Высший приоритет: уклонение от стрел, лазеров, руки скелета, ледяных щитов и артиллерии грибов
    for idx_x, idx_y, weight in ((16, 17, 6.0), (18, 19, 4.0)):
        px_th = float(latest.item(idx_x))
        py_th = float(latest.item(idx_y))
        dist = math.hypot(px_th, py_th)
        if 0.001 < dist < 0.22:
            urgency = ((0.22 - dist) / 0.22) ** 1.2
            push = urgency * weight
            vx -= (px_th / dist) * push
            vy -= (py_th / dist) * push
            
    # 4. Защита от упирания в края арены (с учётом расширения до 11 колонок)
    if px_norm < -0.96 and vx < 0: vx = 0.0
    if px_norm > 0.96 and vx > 0: vx = 0.0
    if py_norm > 0.15 and vy > 0: vy = -0.5

    move_act = 0
    if math.hypot(vx, vy) >= 0.25:
        angle = math.degrees(math.atan2(vy, vx))
        if -22.5 <= angle < 22.5: move_act = 2
        elif 22.5 <= angle < 67.5: move_act = 6
        elif 67.5 <= angle < 112.5: move_act = 3
        elif 112.5 <= angle < 157.5: move_act = 5
        elif angle >= 157.5 or angle < -157.5: move_act = 1
        elif -157.5 <= angle < -112.5: move_act = 7
        elif -112.5 <= angle < -67.5: move_act = 4
        else: move_act = 8

    # 5. Восстанавливаем оптимальный квадрат сетки (0..109) из нормализованного сигнала
    best_aim_cell = int(round(float(latest.item(20)) * 54.5 + 54.5))
    best_aim_cell = max(0, min(109, best_aim_cell))

    return (move_act, best_aim_cell)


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
