python -m venv venv
call venv/scripts/activate

python.exe -m pip install --upgrade pip
pip uninstall -y torch
pip install torch --index-url https://download.pytorch.org/whl/cu126
pip install mss pydirectinput numpy pynput keyboard
pip install gymnasium==0.29.1 stable-baselines3[extra]==2.3.2

cmd
