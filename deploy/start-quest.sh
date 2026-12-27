#!/usr/bin/env bash
set -e
set -o pipefail
cd -- "$(dirname -- "$(readlink -f -- "$0")")/.."
source /opt/ros/humble/setup.bash
source /home/agi/app/share/genie_msgs/local_setup.bash
source /home/agi/app/bin/vr_control_py/local_setup.bash
export LD_LIBRARY_PATH="/home/agi/app/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export ROS_LOCALHOST_ONLY=1 RMW_IMPLEMENTATION=rmw_fastrtps_cpp
# The internal vendor discovery address is independent of the Quest wireless IP.
export LOCATOR_IP="${LOCATOR_IP:?Set LOCATOR_IP in /etc/default/quest-g01}"
export AORTA_DISCOVERY_URI="${AORTA_DISCOVERY_URI:-http://$LOCATOR_IP:2379}"
export PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Optional, isolated motion dependency directory; never replace vendor NumPy/SciPy.
motion_deps="${QUEST_MOTION_DEPS:-/data/agi/quest-service/python-motion}"
if [ -d "$motion_deps" ]; then
  export PYTHONPATH="$motion_deps${PYTHONPATH:+:$PYTHONPATH}"
fi
export PYTHONPATH="/opt/quest-g01/python-deps${PYTHONPATH:+:$PYTHONPATH}"
test -n "$QUEST_ROBOT_HOST"
test -n "$QUEST_PAIR_DIR"
test -n "$QUEST_LOG_DIR"
/usr/bin/python3 -B service_prepare.py
exec /usr/bin/python3 -B -u quest_server.py \
  --host "$QUEST_ROBOT_HOST" --port 18766 \
  --cert "$QUEST_PAIR_DIR/receiver.crt" --key-file "$QUEST_PAIR_DIR/tls.key" \
  --capture-key-file "$QUEST_PAIR_DIR/pair.txt" \
  --copilot-input-check --copilot-teleop \
  --log-dir "$QUEST_LOG_DIR/sessions" --worker-log "$QUEST_LOG_DIR/vr-control.log"
