#!/usr/bin/env bash
# 体验副本启动脚本：独立端口/数据 + 本机执行与写类工具禁用 + 读监狱（方案 A 分享用）
cd "$(dirname "$0")"
PORT=8766
# 杀掉占用 8766 的全部旧副本（Windows 允许多进程同绑端口——只杀第一个会导致
# 旧实例滞留、新配置不生效，实测踩坑）
for PID in $(netstat -ano 2>/dev/null | grep ":$PORT " | grep LISTEN | awk '{print $5}' | sort -u); do
  echo ">> 杀掉旧副本 PID $PID"
  taskkill /F /PID "$PID" >/dev/null 2>&1 || true
done
sleep 1
SA_PORT=8766 \
SA_MEMORY_PATH=guest_memory.db \
SA_CHECKPOINT_DB=guest_checkpoints.db \
SA_SYNAPSE_DB=guest_synapses.json \
SA_HITL_MODE=default \
SA_DISABLE_TOOLS="powershell,code_exec,delete_file,db_execute,edit_file,write_file,move_file,rename_file,copy_file,create_directory,run_skill_script,parallel_delegate,a2a_delegate,task_create,task_done,task_progress,task_resume,image_gen" \
SA_READ_JAIL=1 \
SA_WORKDIR="D:/Agent/axiom-synapse/workspace-guest" \
SA_HISTORY_FILE="D:/Agent/axiom-synapse/guest_chat_history.json" \
SA_ARTIFACTS_DB="D:/Agent/axiom-synapse/guest_artifacts.db" \
SA_TRANSCRIPTS_DB="D:/Agent/axiom-synapse/guest_transcripts.db" \
.venv/Scripts/python.exe -m app.fastapi_server
