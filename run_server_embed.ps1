$ErrorActionPreference = "Stop"
# 暂定 bge-small-zh-v1.5（fastembed 进程内，24M，CPU ~10-30ms，已从 hf-mirror 缓存到本地）
# 注：bge-m3 不在 fastembed 0.8.0 注册表，且 hf-mirror 走 Xet 桥导致快照链接失败 → 语义路死。
# 要上 bge-m3 须改走 SA_EMBED_BACKEND=openai-compat（vLLM/llama.cpp/TEI 提供 /v1/embeddings）。
$env:SA_EMBED_MODEL_HF = "BAAI/bge-small-zh-v1.5"
$env:HF_ENDPOINT = "https://hf-mirror.com"
$py  = "D:\Agent\synapse-agent\.venv\Scripts\python.exe"
$wd  = "D:\Agent\synapse-agent"
$log = "$wd\.embed_server.log"
$err = "$wd\.embed_server.err.log"
# 以分离进程启动，脚本结束后服务仍驻留；stdout/stderr 分文件重定向
# （Start-Process 不允许两者指向同一文件），合并查看用 Get-Content 两个文件。
$proc = Start-Process -FilePath $py -ArgumentList "-m","app.server" -WorkingDirectory $wd -PassThru -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err
$proc.Id | Out-File -FilePath "$wd\.embed_server_pid" -Encoding ascii
Write-Output "started new agent pid=$($proc.Id) log=$log"
