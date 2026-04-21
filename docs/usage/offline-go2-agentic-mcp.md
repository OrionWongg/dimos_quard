# Unitree Go2 Agentic Absolute Offline Runbook

本文档记录当前机器上一套可复现的「绝对离线」启动流程，包含：

- 离线 CLIP embedding 服务（独立进程）
- 离线 `dimos` daemon 启动（`unitree-go2-agentic`，非 `...-mcp`）
- 常见故障排查（不访问 HuggingFace）

---

## 0. 目标与约束

目标：

1. 启动 `unitree-go2-agentic` 守护进程（当前仓库可用蓝图）；
2. 启动独立 CLIP 服务（GPU 环境）；
3. 整体运行时不访问 HuggingFace（HF）。

约束：

- 本机已有本地 Moondream 模型目录：
  - `/home/turing/.cache/modelscope/hub/models/vikhyatk/moondream2`
- 本机已有本地 CLIP ONNX 资源（`models_clip`）

---

## 1. 一次性环境准备（建议）

### 1.1 建议使用源码路径运行

避免旧版 `site-packages` 与工作区源码不一致：

```bash
cd /home/turing/dimos
uv pip install --python .venv/bin/python -e /home/turing/dimos
```

### 1.2 统一命令入口（避免环境漂移）

以下命令都建议显式使用 `.venv` 二进制，避免系统 shell 未激活时出现 `dimos: command not found` 或导入路径漂移：

```bash
/home/turing/dimos/.venv/bin/dimos ...
/home/turing/dimos/.venv/bin/python ...
```

### 1.3 外部 Python 环境（跑 CLIP 服务）依赖

```bash
python3 -m pip install --user -U pillow fastapi uvicorn requests transformers
```

---

## 2. `.env` 离线配置

在 `/home/turing/dimos/.env` 中确保包含以下项：

```env
# --- 基础 ---
ROBOT_IP=192.168.123.161
OPENAI_API_KEY=...
OPENAI_BASE_URL=...

# --- 外置 CLIP embedding 服务 ---
DIMOS_SPATIAL_EMBEDDING_PROVIDER=remote
DIMOS_SPATIAL_EMBEDDING_SERVICE_URL=http://127.0.0.1:18080
DIMOS_SPATIAL_EMBEDDING_TIMEOUT_S=15

# --- 本地 Moondream 路径（关键）---
DIMOS_MOONDREAM_MODEL_PATH=/home/turing/.cache/modelscope/hub/models/vikhyatk/moondream2
```

说明：

- `DIMOS_SPATIAL_EMBEDDING_PROVIDER=remote` 让 SpatialMemory 不再在 `.venv` 内初始化本地 CLIP。
- `DIMOS_MOONDREAM_MODEL_PATH` 强制检测模型从本地目录读取。

---

## 2.1 启动前自检（强烈建议）

```bash
/home/turing/dimos/.venv/bin/dimos list | rg "unitree-go2-agentic$|unitree-go2-agentic-mcp"
```

期望：只看到 `unitree-go2-agentic`（如果没有 `...-mcp`，属于正常）。

---

## 3. 启动离线 CLIP 服务（独立终端 A）

```bash
cd /home/turing/dimos
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
PYTHONPATH=/home/turing/dimos \
python3 /home/turing/dimos/dimos/agents_deprecated/memory/demo_clip_embedding_service.py \
  --host 0.0.0.0 --port 18080
```

### 3.1 服务健康检查（终端 B）

```bash
curl http://127.0.0.1:18080/healthz
```

期望输出：

```json
{"status":"ok"}
```

---

## 4. 启动离线 daemon（终端 B）

先停旧进程：

```bash
cd /home/turing/dimos
/home/turing/dimos/.venv/bin/dimos stop
```

再以离线模式启动（同时禁用语音）：

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
/home/turing/dimos/.venv/bin/dimos run unitree-go2-agentic --daemon --disable speak-skill
```

---

## 5. 运行后验证点

### 5.1 验证远程 embedding 生效

日志中应出现类似：

- `SpatialMemory embedding provider configured`
- `provider_type=remote`

且不应再出现：

- `Specified provider 'CUDAExecutionProvider' is not in available provider names`

### 5.2 验证无语音播报

由于使用了 `--disable speak-skill`，不应再看到 `speak(...)` 工具调用。

### 5.3 验证不访问 HF

启动和运行期间不应再出现：

- `https://huggingface.co/...`
- `Can't load processor for ...`

---

## 6. 常见问题与处理

### 6.1 `look_out_for` 报 HF/SSL 错误

原因：检测链走 Moondream，若未正确使用本地路径或离线变量，会尝试联网。

处理：

1. 检查 `.env` 中 `DIMOS_MOONDREAM_MODEL_PATH`；
2. 用 `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1` 启动 daemon；
3. 确认本地路径存在模型文件（`config.json`、权重等）。

### 6.2 只想先跑控制，不要视觉检测

可临时禁用检测循环：

```bash
/home/turing/dimos/.venv/bin/dimos run unitree-go2-agentic --daemon --disable speak-skill --disable perceive-loop-skill
```

---

## 7. 常用命令速查

```bash
# 1) 启动离线 CLIP 服务
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
PYTHONPATH=/home/turing/dimos \
python3 /home/turing/dimos/dimos/agents_deprecated/memory/demo_clip_embedding_service.py \
  --host 0.0.0.0 --port 18080

# 2) 健康检查
curl http://127.0.0.1:18080/healthz

# 3) 启动离线 daemon（静默）
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
/home/turing/dimos/.venv/bin/dimos run unitree-go2-agentic --daemon --disable speak-skill

# 4) 停止
/home/turing/dimos/.venv/bin/dimos stop
```

