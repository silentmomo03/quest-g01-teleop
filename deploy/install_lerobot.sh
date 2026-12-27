#!/usr/bin/env bash
set -euo pipefail
# Separate from ROS. The official package is used unchanged; only dataset dependencies
# are installed, avoiding pynput/evdev and unrelated hardware/training integrations.
export_env=/opt/quest-g01/lerobot-env
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
if [ ! -x "$export_env/bin/python" ]; then
  uv venv --python /usr/bin/python3 "$export_env"
fi
uv pip install --python "$export_env/bin/python" --no-deps lerobot==0.4.4
uv pip install --python "$export_env/bin/python" -r "$script_dir/requirements-lerobot.txt"
env -u PYTHONPATH -u LD_LIBRARY_PATH -u LD_PRELOAD "$export_env/bin/python" -c \
  'from lerobot.datasets.lerobot_dataset import LeRobotDataset; import av,h5py; print("LeRobot dataset runtime ready")'
