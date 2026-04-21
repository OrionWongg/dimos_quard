#!/usr/bin/env python3
# Copyright 2025-2026 Dimensional Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ROS2 CompressedImage bridge process for Python 3.10 runtimes.

Reads ROS topics and prints JSON lines to stdout:
{"topic":"...", "stamp_sec":123, "stamp_nsec":456, "data_b64":"..."}
"""

from __future__ import annotations

import argparse
import struct
import sys
from typing import Any

import cv2
import numpy as np
import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import QoSDurabilityPolicy, QoSHistoryPolicy, QoSProfile, QoSReliabilityPolicy
from sensor_msgs.msg import CompressedImage


class CompressedImageBridgeNode(Node):
    def __init__(
        self,
        topics: list[str],
        output_mode: str,
        decode_mode: str,
        max_width: int,
    ) -> None:
        super().__init__("dimos_ros_compressed_image_bridge")
        self._topics = topics
        self._topic_to_idx = {topic: idx for idx, topic in enumerate(topics)}
        self._output_mode = output_mode
        self._decode_mode = decode_mode
        self._max_width = max(0, max_width)
        self._use_cuda_decode = self._configure_decoder()
        qos = QoSProfile(
            reliability=QoSReliabilityPolicy.BEST_EFFORT,
            history=QoSHistoryPolicy.KEEP_LAST,
            durability=QoSDurabilityPolicy.VOLATILE,
            depth=1,
        )

        for topic in topics:
            self.create_subscription(
                CompressedImage,
                topic,
                lambda msg, t=topic: self._on_message(msg, t),
                qos,
            )

    def _configure_decoder(self) -> bool:
        if self._output_mode != "decoded":
            print("[bridge] output=compressed decode=none", file=sys.stderr, flush=True)
            return False
        cuda_available = (
            hasattr(cv2, "cuda")
            and hasattr(cv2.cuda, "getCudaEnabledDeviceCount")
            and cv2.cuda.getCudaEnabledDeviceCount() > 0
            and hasattr(cv2.cuda, "imdecode")
        )
        selected = False
        if self._decode_mode == "cuda":
            selected = cuda_available
        elif self._decode_mode == "cpu":
            selected = False
        else:
            selected = cuda_available

        mode = "cuda" if selected else "cpu"
        print(
            f"[bridge] output=decoded requested={self._decode_mode} cuda_available={cuda_available} active={mode} max_width={self._max_width}",
            file=sys.stderr,
            flush=True,
        )
        return selected

    def _decode_frame(self, data: bytes) -> np.ndarray[Any, Any] | None:
        encoded_np = np.frombuffer(data, dtype=np.uint8)
        if not self._use_cuda_decode:
            return cv2.imdecode(encoded_np, cv2.IMREAD_COLOR)
        try:
            gpu_mat = cv2.cuda.imdecode(encoded_np, cv2.IMREAD_COLOR)
            return gpu_mat.download()
        except Exception:
            self._use_cuda_decode = False
            return cv2.imdecode(encoded_np, cv2.IMREAD_COLOR)

    def _on_message(self, msg: CompressedImage, topic: str) -> None:
        topic_idx = self._topic_to_idx.get(topic)
        if topic_idx is None:
            return
        data = bytes(msg.data)
        sec = int(msg.header.stamp.sec)
        nsec = int(msg.header.stamp.nanosec)

        if self._output_mode == "decoded":
            frame = self._decode_frame(data)
            if frame is None:
                return
            if self._max_width > 0 and frame.shape[1] > self._max_width:
                scale = float(self._max_width) / float(frame.shape[1])
                target_h = max(1, int(frame.shape[0] * scale))
                frame = cv2.resize(frame, (self._max_width, target_h), interpolation=cv2.INTER_AREA)
            frame_bytes = frame.tobytes()
            h, w = frame.shape[:2]
            c = 1 if frame.ndim == 2 else frame.shape[2]
            header = struct.pack("<4sBIIIIII", b"DCD1", topic_idx, sec, nsec, h, w, c, len(frame_bytes))
            sys.stdout.buffer.write(header)
            sys.stdout.buffer.write(frame_bytes)
            sys.stdout.buffer.flush()
            return

        header = struct.pack("<4sBIII", b"DCB1", topic_idx, sec, nsec, len(data))
        sys.stdout.buffer.write(header)
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--topics", required=True, help="comma separated ROS topic list")
    parser.add_argument(
        "--output",
        default="compressed",
        choices=["compressed", "decoded"],
        help="Bridge payload format sent to parent process",
    )
    parser.add_argument(
        "--decode",
        default="auto",
        choices=["auto", "cpu", "cuda"],
        help="Decoder mode when --output decoded is used",
    )
    parser.add_argument("--max-width", type=int, default=0, help="Optional resize width for decoded output")
    args = parser.parse_args()
    topics = [topic.strip() for topic in args.topics.split(",") if topic.strip()]
    if not topics:
        return 1

    rclpy.init()
    node = CompressedImageBridgeNode(
        topics=topics,
        output_mode=args.output,
        decode_mode=args.decode,
        max_width=args.max_width,
    )
    executor = SingleThreadedExecutor()
    executor.add_node(node)

    try:
        while rclpy.ok():
            executor.spin_once(timeout_sec=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        node.destroy_node()
        rclpy.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
