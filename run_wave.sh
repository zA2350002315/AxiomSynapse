#!/usr/bin/env bash
# M1-M3 测试波：5 个同型探索微任务（独立线程），让路径指纹收敛并达固化阈值
cd "$(dirname "$0")"
PROMPT='用 grep_code 在 app 目录搜索 _EXPLORE_TOOLS，然后用 read_file_lines 读定义附近几行，最后只回答它包含哪些工具名。不要做任何其他事。'
for i in 1 2 3 4 5; do
  echo "=== wave run $i start $(date +%H:%M:%S) ==="
  curl -s -m 300 -X POST http://127.0.0.1:8765/api/chat \
    -H "Content-Type: application/json" \
    -d "{\"thread_id\": \"m1wave-a$i\", \"messages\": [{\"role\": \"user\", \"content\": \"$PROMPT\"}]}" \
    -o "_wave_$i.json" -w "run$i http:%{http_code}\n"
  sleep 2
done
echo "=== wave done $(date +%H:%M:%S) ==="
