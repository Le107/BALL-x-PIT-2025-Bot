import os
import time
import keyboard
import pydirectinput
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv, VecFrameStack
import ball_env

pydirectinput.PAUSE = 0
pydirectinput.FAILSAFE = False

# Гарантируем стандартную скорость игры 1.0x в боевом режиме
ball_env.TIME_SCALE = 1.0

MODEL_PATH = "models/ball_x_pit_ricochet_saved"

if not os.path.exists(MODEL_PATH + ".zip"):
    print(f"[ОШИБКА] Обученная модель {MODEL_PATH}.zip не найдена!")
    print("Сначала запустите train_bot.py, дайте боту потренироваться и нажмите F12 для сохранения.")
    exit(1)

print("Запуск боевого режима через 3 секунды! Убедитесь, что игра BALL x PIT открыта...")
time.sleep(3)

env = DummyVecEnv(list((lambda: ball_env.BallXPitEnv(),)))
env = VecFrameStack(env, n_stack=4)

print(f"[ИНФО] Загружаем обученную модель {MODEL_PATH}.zip...")
model = PPO.load(MODEL_PATH, env=env)

print("\n=== БОТ ЗАПУЩЕН В ИГРОВОМ РЕЖИМЕ (1.0x) ===")
print("  WASD / Мышь — Временно перехватить управление вручную")
print("  F12         — Остановить бота и выйти\n")

obs = env.reset()

try:
    while True:
        if keyboard.is_pressed("f12"):
            print("\n[ВЫХОД] Нажата клавиша F12. Останавливаем бота...")
            break

        # deterministic=True отключает случайный шум и заставляет нейросеть выбирать лучшие выученные действия
        action, _states = model.predict(obs, deterministic=True)
        obs, rewards, dones, infos = env.step(action)

        if dones.__getitem__(0):
            print("[ИНФО] Забег завершён — автоматически начинаем новый раунд...")
            obs = env.reset()
finally:
    # Возвращаем управление игроку перед выходом
    env.envs.__getitem__(0)._send_to_plugin(active=False, move_x=0.0, move_y=0.0, time_scale=1.0, ui_btn=-1)
    print("Управление полностью возвращено игроку. Бот остановлен.")
