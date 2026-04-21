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

import os
from pathlib import Path
import subprocess
import struct
from threading import Event, Lock, Thread
import time
from typing import Any

import cv2
from dimos.core.core import rpc
from dimos.core.module import Module
from dimos.msgs.sensor_msgs.Image import Image
import numpy as np
from dimos.protocol.pubsub.impl.lcmpubsub import LCM, Topic as LCMTopic
from dimos.protocol.pubsub.impl.rospubsub import ROS_AVAILABLE, RawROS, RawROSTopic
import rerun as rr
from dimos.utils.logging_config import setup_logger

logger = setup_logger()


def _stream_key_from_topic(topic: str) -> str:
    parts = [part for part in topic.strip("/").split("/") if part]
    if parts and parts[0].startswith("cam"):
        return parts[0]
    return topic.strip("/").replace("/", "_")


class RosCompressedCameraBridge(Module):
    """Bridge ROS2 CompressedImage topics to LCM Image topics for Rerun."""

    _raw_ros: RawROS | None = None
    _unsubs: list[Any]
    _lcm: LCM | None = None
    _reader_thread: Thread | None = None
    _bridge_process: subprocess.Popen[str] | None = None
    _publish_mode: str
    _publish_hz: float
    _state_lock: Lock
    _publish_stop: Event
    _publish_thread: Thread | None
    _latest_payloads: dict[str, tuple[bytes | np.ndarray[Any, Any], bool, float, int]]
    _last_sent_seq: dict[str, int]
    _max_width: int
    _decode_mode: str
    _use_cuda_decode: bool
    _stats_interval_s: float
    _stats_last_report_ts: float
    _stats_prev_in: dict[str, int]
    _stats_prev_out: dict[str, int]
    _stats_in_total: dict[str, int]
    _stats_out_total: dict[str, int]
    _stats_latest_lag_ms: dict[str, float]
    _seen_decoded_packet: bool

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        topics_raw = os.getenv(
            "DIMOS_COMPRESSED_IMAGE_TOPICS",
            os.getenv(
                "DIMOS_WEB_COMPRESSED_IMAGE_TOPICS",
                "/cam0/image_raw/compressed,/cam1/image_raw/compressed,/cam4/image_raw/compressed,/cam5/image_raw/compressed",
            ),
        )
        self._topics = [topic.strip() for topic in topics_raw.split(",") if topic.strip()]
        self._unsubs = []
        self._publish_hz = max(1.0, float(os.getenv("DIMOS_COMPRESSED_CAMERA_MAX_HZ", "15")))
        self._max_width = max(0, int(os.getenv("DIMOS_COMPRESSED_CAMERA_MAX_WIDTH", "0")))
        self._decode_mode = os.getenv("DIMOS_COMPRESSED_CAMERA_DECODE", "auto").lower()
        if self._decode_mode not in ("auto", "cpu", "cuda"):
            logger.warning(
                f"Invalid DIMOS_COMPRESSED_CAMERA_DECODE={self._decode_mode!r}, falling back to 'auto'"
            )
            self._decode_mode = "auto"
        self._use_cuda_decode = False
        self._stats_interval_s = max(0.5, float(os.getenv("DIMOS_COMPRESSED_CAMERA_STATS_INTERVAL_S", "2")))
        self._stats_last_report_ts = time.monotonic()
        self._stats_prev_in = {}
        self._stats_prev_out = {}
        self._stats_in_total = {}
        self._stats_out_total = {}
        self._stats_latest_lag_ms = {}
        self._seen_decoded_packet = False
        self._state_lock = Lock()
        self._publish_stop = Event()
        self._publish_thread = None
        self._latest_payloads = {}
        self._last_sent_seq = {}
        # Default to LCM so frames land in the same "dimos" recording handled by RerunBridgeModule.
        self._publish_mode = os.getenv("DIMOS_COMPRESSED_CAMERA_OUTPUT", "lcm").lower()
        if self._publish_mode not in ("lcm", "rerun", "both"):
            logger.warning(
                f"Invalid DIMOS_COMPRESSED_CAMERA_OUTPUT={self._publish_mode!r}, falling back to 'lcm'"
            )
            self._publish_mode = "lcm"

    @rpc
    def start(self) -> None:
        super().start()

        if not self._topics:
            logger.warning("No compressed camera topics configured; bridge is disabled")
            return

        self._configure_decoder()

        # Always run publish loop; it performs latest-frame dropping and handles output modes.
        self._publish_stop.clear()
        self._publish_thread = Thread(target=self._publish_loop, daemon=True)
        self._publish_thread.start()

        if self._publish_mode in ("lcm", "both"):
            self._ensure_lcm_pipeline_started()

        if self._publish_mode in ("rerun", "both"):
            try:
                rr.init("dimos_compressed_camera_bridge", spawn=False)
                rr.connect_grpc("rerun+http://127.0.0.1:9876/proxy")
                logger.info("Compressed camera bridge connected to Rerun gRPC")
            except Exception:
                logger.exception("Failed to connect compressed camera bridge to Rerun")
                if self._publish_mode == "rerun":
                    self._publish_mode = "lcm"
                    self._ensure_lcm_pipeline_started()
                    logger.warning("Falling back to LCM output for compressed camera bridge")

        if self._try_start_native_ros_bridge():
            return
        self._start_py310_bridge()

    def _try_start_native_ros_bridge(self) -> bool:
        if not ROS_AVAILABLE:
            logger.warning("ROS 2 unavailable in current interpreter, trying py3.10 bridge")
            return False

        try:
            from sensor_msgs.msg import CompressedImage
        except ImportError:
            logger.warning("sensor_msgs unavailable in current interpreter, trying py3.10 bridge")
            return False

        self._raw_ros = RawROS(node_name="dimos_compressed_camera_bridge")
        self._raw_ros.start()

        for topic in self._topics:
            stream_key = _stream_key_from_topic(topic)

            def on_ros_msg(msg: CompressedImage, _raw_topic: RawROSTopic, key=stream_key) -> None:
                ts = time.time()
                stamp = getattr(msg, "header", None)
                if stamp is not None and getattr(stamp, "stamp", None) is not None:
                    ts = float(stamp.stamp.sec) + float(stamp.stamp.nanosec) / 1e9
                self._submit_encoded(key, bytes(msg.data), ts)

            unsub = self._raw_ros.subscribe(RawROSTopic(topic, CompressedImage), on_ros_msg)
            self._unsubs.append(unsub)
            logger.info(f"Subscribed compressed image topic: {topic} -> /{stream_key}")
        return True

    def _start_py310_bridge(self) -> None:
        bridge_python = os.getenv("DIMOS_ROS_BRIDGE_PYTHON", "python3.10")
        bridge_script = Path(__file__).with_name("ros_compressed_image_bridge.py")
        topics_arg = ",".join(self._topics)
        bridge_output = os.getenv("DIMOS_ROS_BRIDGE_OUTPUT", "decoded")
        bridge_decode = os.getenv("DIMOS_ROS_BRIDGE_DECODE", "auto")
        bridge_max_width = os.getenv(
            "DIMOS_ROS_BRIDGE_MAX_WIDTH",
            str(self._max_width if self._max_width > 0 else 0),
        )

        try:
            self._bridge_process = subprocess.Popen(
                [
                    bridge_python,
                    str(bridge_script),
                    "--topics",
                    topics_arg,
                    "--output",
                    bridge_output,
                    "--decode",
                    bridge_decode,
                    "--max-width",
                    bridge_max_width,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,
                bufsize=0,
            )
        except Exception:
            logger.exception("Failed to start py3.10 ROS bridge process")
            return

        self._reader_thread = Thread(target=self._read_bridge_stdout, daemon=True)
        self._reader_thread.start()
        Thread(target=self._read_bridge_stderr, daemon=True).start()
        logger.info("Started py3.10 ROS bridge process for compressed cameras")

    def _read_bridge_stdout(self) -> None:
        if self._bridge_process is None or self._bridge_process.stdout is None:
            return

        stdout = self._bridge_process.stdout
        while True:
            magic = self._read_exact(stdout, 4)
            if magic is None:
                return
            if magic != b"DCB1":
                if magic == b"DCD1":
                    decoded_header = self._read_exact(stdout, struct.calcsize("<BIIIIII"))
                    if decoded_header is None:
                        return
                    (
                        topic_idx,
                        stamp_sec,
                        stamp_nsec,
                        height,
                        width,
                        channels,
                        payload_len,
                    ) = struct.unpack("<BIIIIII", decoded_header)
                    if topic_idx >= len(self._topics):
                        payload = self._read_exact(stdout, payload_len)
                        if payload is None:
                            return
                        continue
                    payload = self._read_exact(stdout, payload_len)
                    if payload is None:
                        return
                    stream_key = _stream_key_from_topic(self._topics[topic_idx])
                    ts = float(stamp_sec) + float(stamp_nsec) / 1e9 if stamp_sec > 0 else time.time()
                    frame = np.frombuffer(payload, dtype=np.uint8)
                    try:
                        frame = frame.reshape((height, width, channels))
                    except ValueError:
                        logger.warning("Invalid decoded frame payload shape from py3.10 bridge")
                        continue
                    if not self._seen_decoded_packet:
                        self._seen_decoded_packet = True
                        logger.info("Receiving decoded frames from py3.10 bridge")
                    self._submit_decoded(stream_key, frame, ts)
                    continue

                logger.warning("Invalid py3.10 bridge packet magic, resyncing")
                continue

            header = self._read_exact(stdout, struct.calcsize("<BIII"))
            if header is None:
                return
            topic_idx, stamp_sec, stamp_nsec, payload_len = struct.unpack("<BIII", header)
            if topic_idx >= len(self._topics):
                payload = self._read_exact(stdout, payload_len)
                if payload is None:
                    return
                continue

            payload = self._read_exact(stdout, payload_len)
            if payload is None:
                return

            stream_key = _stream_key_from_topic(self._topics[topic_idx])
            ts = float(stamp_sec) + float(stamp_nsec) / 1e9 if stamp_sec > 0 else time.time()
            self._submit_encoded(stream_key, payload, ts)

    def _read_bridge_stderr(self) -> None:
        if self._bridge_process is None or self._bridge_process.stderr is None:
            return
        for line in self._bridge_process.stderr:
            msg = line.decode("utf-8", errors="replace").strip()
            if msg:
                logger.info(f"[py3.10_ros_bridge] {msg}")

    @staticmethod
    def _read_exact(stream: Any, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = stream.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _submit_encoded(self, stream_key: str, encoded: bytes, ts: float) -> None:
        with self._state_lock:
            _, _, _, prev_seq = self._latest_payloads.get(stream_key, (b"", True, 0.0, 0))
            self._latest_payloads[stream_key] = (encoded, True, ts, prev_seq + 1)
            self._stats_in_total[stream_key] = self._stats_in_total.get(stream_key, 0) + 1

    def _submit_decoded(self, stream_key: str, frame: np.ndarray[Any, Any], ts: float) -> None:
        with self._state_lock:
            _, _, _, prev_seq = self._latest_payloads.get(stream_key, (b"", True, 0.0, 0))
            self._latest_payloads[stream_key] = (frame, False, ts, prev_seq + 1)
            self._stats_in_total[stream_key] = self._stats_in_total.get(stream_key, 0) + 1

    def _publish_loop(self) -> None:
        period = 1.0 / self._publish_hz
        while not self._publish_stop.is_set():
            loop_start = time.perf_counter()
            with self._state_lock:
                snapshot = list(self._latest_payloads.items())

            for stream_key, (payload, is_encoded, ts, seq) in snapshot:
                if self._last_sent_seq.get(stream_key, 0) == seq:
                    continue
                self._last_sent_seq[stream_key] = seq
                frame = self._decode_image(payload) if is_encoded else payload
                if frame is None:
                    continue
                if self._max_width > 0 and frame.shape[1] > self._max_width:
                    scale = float(self._max_width) / float(frame.shape[1])
                    target_h = max(1, int(frame.shape[0] * scale))
                    frame = cv2.resize(frame, (self._max_width, target_h), interpolation=cv2.INTER_AREA)
                self._publish_decoded(stream_key, frame, ts)

            elapsed = time.perf_counter() - loop_start
            sleep_s = max(0.0, period - elapsed)
            self._publish_stop.wait(sleep_s)
            self._log_stats_if_due()

    def _publish_decoded(self, stream_key: str, frame: np.ndarray[Any, Any], ts: float) -> None:
        now = time.time()
        lag_ms = max(0.0, (now - ts) * 1000.0)
        with self._state_lock:
            self._stats_out_total[stream_key] = self._stats_out_total.get(stream_key, 0) + 1
            self._stats_latest_lag_ms[stream_key] = lag_ms
        if self._publish_mode in ("rerun", "both"):
            rr.log(f"world/{stream_key}", rr.Image(frame, color_model="BGR"))
        if self._publish_mode in ("lcm", "both") and self._lcm is not None:
            # Map camera stream keys to their optical frame IDs (cam0 -> cam0_optical, etc.)
            optical_frame_id = f"{stream_key}_optical"
            self._lcm.publish(
                LCMTopic(f"/{stream_key}", Image),
                Image.from_opencv(frame, frame_id=optical_frame_id, ts=ts),
            )

    def _log_stats_if_due(self) -> None:
        now_mono = time.monotonic()
        if now_mono - self._stats_last_report_ts < self._stats_interval_s:
            return
        dt = max(1e-6, now_mono - self._stats_last_report_ts)
        self._stats_last_report_ts = now_mono

        with self._state_lock:
            in_totals = dict(self._stats_in_total)
            out_totals = dict(self._stats_out_total)
            lags = dict(self._stats_latest_lag_ms)

        keys = sorted(set(in_totals) | set(out_totals))
        if not keys:
            return

        parts = []
        for key in keys:
            prev_in = self._stats_prev_in.get(key, 0)
            prev_out = self._stats_prev_out.get(key, 0)
            cur_in = in_totals.get(key, 0)
            cur_out = out_totals.get(key, 0)
            in_fps = (cur_in - prev_in) / dt
            out_fps = (cur_out - prev_out) / dt
            lag_ms = lags.get(key, 0.0)
            parts.append(f"{key}:in={in_fps:.1f} out={out_fps:.1f} lag={lag_ms:.0f}ms")
            self._stats_prev_in[key] = cur_in
            self._stats_prev_out[key] = cur_out

        logger.info("Compressed camera stats | " + " | ".join(parts))

    def _ensure_lcm_pipeline_started(self) -> None:
        if self._lcm is None:
            self._lcm = LCM()
            self._lcm.start()

    def _configure_decoder(self) -> None:
        cuda_available = (
            hasattr(cv2, "cuda")
            and hasattr(cv2.cuda, "getCudaEnabledDeviceCount")
            and cv2.cuda.getCudaEnabledDeviceCount() > 0
            and hasattr(cv2.cuda, "imdecode")
        )
        if self._decode_mode == "cuda":
            self._use_cuda_decode = cuda_available
            if not self._use_cuda_decode:
                logger.warning("CUDA decode requested but unavailable, falling back to CPU decode")
        elif self._decode_mode == "cpu":
            self._use_cuda_decode = False
        else:
            self._use_cuda_decode = cuda_available

        mode = "cuda" if self._use_cuda_decode else "cpu"
        logger.info(f"Compressed camera decode mode: {mode}")

    def _decode_image(self, encoded: bytes) -> np.ndarray[Any, Any] | None:
        encoded_np = np.frombuffer(encoded, dtype=np.uint8)
        if not self._use_cuda_decode:
            return cv2.imdecode(encoded_np, cv2.IMREAD_COLOR)

        try:
            # OpenCV CUDA path: decode on GPU, then download for downstream consumers.
            gpu_mat = cv2.cuda.imdecode(encoded_np, cv2.IMREAD_COLOR)
            return gpu_mat.download()
        except Exception:
            logger.exception("CUDA decode failed, switching to CPU decode")
            self._use_cuda_decode = False
            return cv2.imdecode(encoded_np, cv2.IMREAD_COLOR)

    @rpc
    def stop(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:
                logger.exception("Failed to unsubscribe ROS camera topic")
        self._unsubs.clear()

        if self._bridge_process is not None:
            self._bridge_process.terminate()
            try:
                self._bridge_process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._bridge_process.kill()
            self._bridge_process = None
        self._publish_stop.set()
        if self._publish_thread is not None:
            self._publish_thread.join(timeout=1)
            self._publish_thread = None
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=1)
            self._reader_thread = None

        if self._raw_ros is not None:
            self._raw_ros.stop()
            self._raw_ros = None
        if self._lcm is not None:
            self._lcm.stop()
            self._lcm = None

        super().stop()
