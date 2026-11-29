python -m venv venv
call venv/scripts/activate

python.exe -m pip install --upgrade pip
pip install mss opencv-python pydirectinput numpy pynput keyboard
pip uninstall -y gymnasium stable-baselines3
pip install gymnasium==0.29.1 stable-baselines3[extra]==2.3.2

cmd
