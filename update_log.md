# Update Log

> 记录当前工作分支（`dev`）相对 `main` 的未提交改动，方便版本管理与回溯。
> 生成时间：2026-04-21

本次改动围绕三条主线：

1. **Go2 多路相机（ROS2 CompressedImage）接入 + Rerun 可视化修复**
2. **离线运行支持**（本地 Moondream、远程 CLIP embedding 服务、离线 daemon）
3. **MCP / Web 前端 / 小范围健壮性修复**

---

## 1. 新增文件（Untracked）

### 1.1 ROS2 压缩相机桥接

| 文件 | 说明 |
| --- | --- |
| [dimos/agents/ros_compressed_camera_bridge.py](dimos/agents/ros_compressed_camera_bridge.py) | 主桥接模块（~451 行）。订阅 `sensor_msgs/msg/CompressedImage`，支持外部 `python3.10` 子进程模式（解决 py3.12 下 `rclpy` ABI 不兼容），可配置 `decoded / compressed` 输出模式、CUDA/CPU 解码、帧率/分辨率限制，以 LCM 或 Rerun 方式发布到 `dimos` 内部流。 |
| [dimos/agents/ros_compressed_image_bridge.py](dimos/agents/ros_compressed_image_bridge.py) | 较轻量的压缩图像桥接工具（~180 行）。 |

### 1.2 离线 CLIP embedding 服务

| 文件 | 说明 |
| --- | --- |
| [dimos/agents_deprecated/memory/demo_clip_embedding_service.py](dimos/agents_deprecated/memory/demo_clip_embedding_service.py) | 独立 FastAPI 服务（~94 行），暴露 `/healthz` 与 embedding 接口，支持 `HF_HUB_OFFLINE=1` 启动。 |
| [dimos/agents_deprecated/memory/remote_image_embedding.py](dimos/agents_deprecated/memory/remote_image_embedding.py) | `RemoteImageEmbeddingProvider`（~92 行），供 `SpatialMemory` 在 `provider_type=remote` 时替换本地 ONNX 推理。 |

### 1.3 文档

| 文件 | 说明 |
| --- | --- |
| [CAMERA_TRANSFORM_FIX_SUMMARY.md](CAMERA_TRANSFORM_FIX_SUMMARY.md) | 4 路相机 TF 不随机器人移动问题的根因与修复说明。 |
| [docs/usage/ros2-compressed-cameras-to-dimos.md](docs/usage/ros2-compressed-cameras-to-dimos.md) | ROS2 `CompressedImage` → DimOS 的完整接入与低延迟调参手册。 |
| [docs/usage/offline-go2-agentic-mcp.md](docs/usage/offline-go2-agentic-mcp.md) | Unitree Go2 绝对离线启动 runbook（本地 Moondream + 远程 CLIP + 离线 daemon）。 |

---

## 2. 修改文件（Modified）

### 2.1 相机 / TF / Rerun 可视化

- [dimos/robot/unitree/go2/connection.py:270-360](dimos/robot/unitree/go2/connection.py#L270-L360)
  在 `_odom_to_tf()` 中为 `cam0/cam1/cam4/cam5` 动态发布 `base_link → camN_link → camN_optical` 两级 TF，使 4 路相机图像随机器人移动而移动。
- [dimos/robot/unitree/go2/blueprints/basic/unitree_go2_basic.py](dimos/robot/unitree/go2/blueprints/basic/unitree_go2_basic.py)
  恢复 `_static_cam_pinhole` 中 `rr.Transform3D(parent_frame=...)` 的父帧绑定；静态 dict 增补 4 路 pinhole 条目（+164 行改动）。
- （新增相关文件见 §1.1 的 `ros_compressed_camera_bridge.py`）
  将图像 `frame_id` 从 `"camN"` 改为 `"camN_optical"`，修复 Rerun frame 层级错位。

### 2.2 离线 / 远程 embedding

- [dimos/perception/spatial_perception.py](dimos/perception/spatial_perception.py)
  `SpatialConfig` 新增 `embedding_provider_type` / `embedding_service_url` / `embedding_request_timeout_s`，均可通过环境变量覆盖：
  `DIMOS_SPATIAL_EMBEDDING_PROVIDER` / `DIMOS_SPATIAL_EMBEDDING_SERVICE_URL` / `DIMOS_SPATIAL_EMBEDDING_TIMEOUT_S`。
  `SpatialMemory.__init__` 根据配置在 `ImageEmbeddingProvider`（本地 ONNX）与 `RemoteImageEmbeddingProvider` 之间切换，并记录 provider 来源。
- [dimos/agents_deprecated/memory/image_embedding.py](dimos/agents_deprecated/memory/image_embedding.py)
  CLIP 加载增加：① 用 `ort.get_available_providers()` 过滤不可用 ExecutionProvider（避免 `CUDAExecutionProvider not in available`）；② 优先从本地目录读取 `preprocessor_config.json`（`local_files_only=True`），缺失时再 fallback 到 HF id。
- [dimos/models/vl/moondream.py](dimos/models/vl/moondream.py)
  `MoondreamVlModel._model` 读取 `DIMOS_MOONDREAM_MODEL_PATH`，存在则强制 `local_files_only=True`，支持完全离线加载。

### 2.3 MCP / 其它

- [dimos/agents/mcp/mcp_client.py](dimos/agents/mcp/mcp_client.py)
  - 默认模型改为 `openai:qwen-plus`（适配 DashScope 兼容模式）。
  - `_append_image_to_history` 兼容 `agent_encode` 返回单 block 或 block 列表两种形式，避免 `HumanMessage.content` 结构非法。
- [dimos/agents/web_human_input.py](dimos/agents/web_human_input.py)
  新增模块（+187 行），用于 Web 侧 human-in-the-loop 输入通道。
- [dimos/web/dimos_interface/src/App.svelte](dimos/web/dimos_interface/src/App.svelte)
  `onMount` 中自动调用 `showStream()`，视频后端暂不可用时静默失败，保持 UI 可用。
- [dimos/navigation/replanning_a_star/path_clearance.py](dimos/navigation/replanning_a_star/path_clearance.py)
  `_path_lookup_distance` 从 `3.0` 调为 `5.0`，延长重规划前瞻距离。
- [default.env](default.env)
  增加 `OPENAI_BASE_URL`（DashScope 兼容端点）与 `ROBOT_IP` 默认值；`OPENAI_API_KEY` 填充了开发密钥。
  ⚠️ **提交前需确认是否将 `OPENAI_API_KEY` 从 `default.env` 移出**，避免真实密钥入库。

### 2.4 删除

- `.envrc.venv`（已删除，原为 direnv 辅助脚本）。

---

## 3. 环境变量速查（本次新增/用到）

| 变量 | 作用 | 参考 |
| --- | --- | --- |
| `DIMOS_SPATIAL_EMBEDDING_PROVIDER` | `local` / `remote`，切换 CLIP 来源 | spatial_perception.py |
| `DIMOS_SPATIAL_EMBEDDING_SERVICE_URL` | 远程 embedding 服务地址 | spatial_perception.py |
| `DIMOS_SPATIAL_EMBEDDING_TIMEOUT_S` | 远程 embedding 请求超时 | spatial_perception.py |
| `DIMOS_MOONDREAM_MODEL_PATH` | 本地 Moondream 模型目录（设置后强制 `local_files_only`） | moondream.py |
| `DIMOS_COMPRESSED_IMAGE_TOPICS` | 订阅的 ROS2 压缩话题列表 | ros2-compressed-cameras-to-dimos.md |
| `DIMOS_ROS_BRIDGE_PYTHON` | 外部 ROS 桥接 Python（py3.10） | 同上 |
| `DIMOS_ROS_BRIDGE_OUTPUT` | `decoded` / `compressed` | 同上 |
| `DIMOS_ROS_BRIDGE_DECODE` | `auto` / `cpu` / `cuda` | 同上 |
| `DIMOS_ROS_BRIDGE_MAX_WIDTH` | 解码后宽度上限（降延迟） | 同上 |
| `DIMOS_COMPRESSED_CAMERA_OUTPUT` | `lcm` / `rerun` / `both` | 同上 |
| `DIMOS_COMPRESSED_CAMERA_MAX_HZ` | 发布帧率上限 | 同上 |
| `DIMOS_COMPRESSED_CAMERA_DECODE` | dimos 侧解码模式 | 同上 |
| `DIMOS_COMPRESSED_CAMERA_STATS_INTERVAL_S` | 统计日志间隔 | 同上 |
| `HF_HUB_OFFLINE` / `TRANSFORMERS_OFFLINE` | 全链路离线 | offline runbook |

---

## 4. 提交建议（分组方便拆 PR）

1. **feat(go2/cameras)**: 新增 `ros_compressed_camera_bridge.py` + `ros_compressed_image_bridge.py` + 文档 `ros2-compressed-cameras-to-dimos.md`。
2. **fix(go2/tf)**: `connection.py` 动态 TF、`unitree_go2_basic.py` pinhole 父帧绑定 + `CAMERA_TRANSFORM_FIX_SUMMARY.md`。
3. **feat(spatial/embedding)**: `spatial_perception.py` + `image_embedding.py` + 新增 `remote_image_embedding.py` / `demo_clip_embedding_service.py`。
4. **feat(offline)**: `moondream.py` 本地加载 + `offline-go2-agentic-mcp.md`。
5. **fix(mcp)**: `mcp_client.py` 默认模型与 image block 兼容。
6. **feat(web)**: `App.svelte` 自动拉流 + `web_human_input.py`。
7. **tune(nav)**: `path_clearance.py` 前瞻距离 3→5。
8. **chore(env)**: `default.env` 调整（⚠️提交前清理密钥）、移除 `.envrc.venv`。
