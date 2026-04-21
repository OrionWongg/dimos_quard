# ROS2 相机话题接入 DimOS（CompressedImage）

本文档说明如何将 ROS2 的 `sensor_msgs/msg/CompressedImage` 相机话题接入 `dimos`，并在 Rerun 中显示四路相机。

适用场景：

- `dimos` 主环境是 Python 3.12
- ROS Humble 在系统 Python 3.10
- 相机话题示例：
  - `/cam0/image_raw/compressed`（左后）
  - `/cam1/image_raw/compressed`（右后）
  - `/cam4/image_raw/compressed`（右前）
  - `/cam5/image_raw/compressed`（左前）

---

## 1. 总体架构

当前接入链路如下：

1. 外部 ROS2 进程订阅 `CompressedImage`；
2. 将数据（压缩帧或已解码帧）通过二进制协议发送给 `dimos` 内桥接模块；
3. `dimos` 桥接模块再发布到内部可视化流；
4. Rerun 显示 `world/cam0`、`world/cam1`、`world/cam4`、`world/cam5`。

说明：

- 当 `dimos` 环境内无法直接导入 `rclpy`（常见于 py3.12 + ROS Humble）时，会自动使用外部 `python3.10` 桥接。
- 已支持“外部环境解码，再传回 dimos”的模式。

---

## 2. 前置检查

在终端确认 ROS2 话题存在：

```bash
ros2 topic list
ros2 topic info /cam0/image_raw/compressed -v
```

确认类型为：

```text
sensor_msgs/msg/CompressedImage
```

---

## 3. 推荐环境变量（低延迟）

先 `source` ROS 和 `dimos` venv：

```bash
source /opt/ros/humble/setup.bash
source /home/turing/dimos/.venv/bin/activate
```

然后设置以下参数（推荐值）：

```bash
# 1) 输入话题列表（逗号分隔）
export DIMOS_COMPRESSED_IMAGE_TOPICS=/cam0/image_raw/compressed,/cam1/image_raw/compressed,/cam4/image_raw/compressed,/cam5/image_raw/compressed

# 2) 外部桥接 Python（用于 ROS Humble）
export DIMOS_ROS_BRIDGE_PYTHON=/usr/bin/python3.10

# 3) 外部桥接输出模式
# decoded: 外部进程先解码，再传给 dimos
# compressed: 传压缩帧，dimos 内解码
export DIMOS_ROS_BRIDGE_OUTPUT=decoded

# 4) 外部桥接解码模式
# auto/cpu/cuda
export DIMOS_ROS_BRIDGE_DECODE=cuda

# 5) 外部桥接解码后的宽度限制（降低延迟常用）
export DIMOS_ROS_BRIDGE_MAX_WIDTH=640

# 6) dimos 发布模式
# lcm: 推荐，进入同一 dimos recording
# rerun: 直接写 rerun，可能形成独立 recording
# both: 两者都写
export DIMOS_COMPRESSED_CAMERA_OUTPUT=lcm

# 7) 目标输出帧率（桥接发布上限）
export DIMOS_COMPRESSED_CAMERA_MAX_HZ=15

# 8) dimos 侧解码模式（仅在接收压缩帧时生效）
export DIMOS_COMPRESSED_CAMERA_DECODE=auto

# 9) 运行时统计日志间隔（秒）
export DIMOS_COMPRESSED_CAMERA_STATS_INTERVAL_S=2
```

---

## 4. 启动 DimOS（Rerun）

```bash
dimos stop
dimos --viewer rerun run unitree-go2
```

---

## 5. 运行中日志验证

### 5.1 桥接是否启动

日志中应出现类似：

- `Started py3.10 ROS bridge process for compressed cameras`
- `Subscribed compressed image topic: /cam0/image_raw/compressed -> /cam0`

### 5.2 外部解码模式

日志中应出现类似：

- `[bridge] output=decoded requested=cuda cuda_available=True active=cuda max_width=640`

若看到 `active=cpu`，说明外部 OpenCV CUDA 解码不可用，已自动回退 CPU。

### 5.3 实时性能统计

日志会周期打印：

- `Compressed camera stats | cam0:in=... out=... lag=...ms | ...`

指标含义：

- `in`：桥接输入帧率
- `out`：最终发布帧率
- `lag`：端到端延迟（毫秒）

---

## 6. 在 Rerun 中检查

确认这些 stream 出现：

- `world/cam0`
- `world/cam1`
- `world/cam4`
- `world/cam5`

若 2D 画面有图而 3D 看起来位置怪，优先检查 TF 与 pinhole 参数，而不是链路连通性。

---

## 7. 常见问题

### 7.1 `rclpy` 导入失败（py3.12 报错）

现象：`No module named rclpy._rclpy_pybind11`

原因：ROS Humble 通常是 py3.10 ABI，和 py3.12 不兼容。

处理：

- 保持 `dimos` 主环境 py3.12；
- 设置 `DIMOS_ROS_BRIDGE_PYTHON=/usr/bin/python3.10`；
- 让外部 py3.10 进程承担 ROS 订阅。

### 7.2 请求 CUDA 解码但回退 CPU

现象：`CUDA decode requested but unavailable, falling back to CPU decode`

原因：当前 OpenCV 构建未包含可用的 `cv2.cuda.imdecode` 或 CUDA 设备不可用。

处理：

- 在外部桥接环境确认 `cv2.cuda.getCudaEnabledDeviceCount()>0` 且有 `cv2.cuda.imdecode`；
- 或改用 `DIMOS_ROS_BRIDGE_DECODE=cpu` 保持稳定。

### 7.3 画面有图但延迟大

优先调这些参数：

```bash
export DIMOS_ROS_BRIDGE_OUTPUT=decoded
export DIMOS_ROS_BRIDGE_MAX_WIDTH=640
export DIMOS_COMPRESSED_CAMERA_MAX_HZ=12
```

说明：

- `decoded + 限宽` 往往能显著降低延迟；
- `MAX_HZ` 过高会增加处理压力，建议按机器性能 10~15 调整。

---

## 8. 一键示例（可直接粘贴）

```bash
cd /home/turing/dimos
source /opt/ros/humble/setup.bash
source /home/turing/dimos/.venv/bin/activate

export DIMOS_COMPRESSED_IMAGE_TOPICS=/cam0/image_raw/compressed,/cam1/image_raw/compressed,/cam4/image_raw/compressed,/cam5/image_raw/compressed
export DIMOS_ROS_BRIDGE_PYTHON=/usr/bin/python3.10
export DIMOS_ROS_BRIDGE_OUTPUT=decoded
export DIMOS_ROS_BRIDGE_DECODE=cuda
export DIMOS_ROS_BRIDGE_MAX_WIDTH=640
export DIMOS_COMPRESSED_CAMERA_OUTPUT=lcm
export DIMOS_COMPRESSED_CAMERA_MAX_HZ=15
export DIMOS_COMPRESSED_CAMERA_STATS_INTERVAL_S=2

dimos stop
dimos --viewer rerun run unitree-go2
```

