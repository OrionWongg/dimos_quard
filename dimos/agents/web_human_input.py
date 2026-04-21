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
import base64
import json
from pathlib import Path
import subprocess
from threading import Thread
from collections.abc import Callable
from typing import TYPE_CHECKING
import time

import cv2
import numpy as np
import reactivex as rx
import reactivex.operators as ops

from dimos.constants import DEFAULT_THREAD_JOIN_TIMEOUT
from dimos.core.core import rpc
from dimos.core.module import Module
from dimos.core.transport import pLCMTransport
from dimos.msgs.sensor_msgs.Image import Image
from dimos.protocol.pubsub.impl.lcmpubsub import LCM, Topic as LCMTopic
from dimos.protocol.pubsub.impl.rospubsub import ROS_AVAILABLE, RawROS, RawROSTopic
from dimos.stream.audio.node_normalizer import AudioNormalizer
from dimos.utils.logging_config import setup_logger
from dimos.web.robot_web_interface import RobotWebInterface

if TYPE_CHECKING:
    from dimos.stream.audio.base import AudioEvent

logger = setup_logger()


def _stream_key_from_topic(topic: str) -> str:
    parts = [part for part in topic.strip("/").split("/") if part]
    if parts and parts[0].startswith("cam"):
        return parts[0]
    return topic.strip("/").replace("/", "_")


class _RosCompressedImageBridge:
    """Subscribe ROS CompressedImage topics and expose decoded OpenCV frames."""

    def __init__(self, topics: list[str]) -> None:
        self._topics = [topic.strip() for topic in topics if topic.strip()]
        self.streams: dict[str, rx.subject.Subject[np.ndarray]] = {
            _stream_key_from_topic(topic): rx.subject.Subject() for topic in self._topics
        }
        self._raw_ros: RawROS | None = None
        self._unsubs: list[Callable[[], None]] = []
        self._lcm: LCM | None = None
        self._reader_thread: Thread | None = None
        self._bridge_process: subprocess.Popen[str] | None = None

    def start(self) -> None:
        if not self._topics:
            return

        self._lcm = LCM()
        self._lcm.start()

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

        self._raw_ros = RawROS(node_name="dimos_web_camera_bridge")
        self._raw_ros.start()

        for topic in self._topics:
            stream_key = _stream_key_from_topic(topic)
            subject = self.streams[stream_key]

            def on_ros_msg(msg: CompressedImage, _raw_topic: RawROSTopic, sub=subject) -> None:
                image_array = np.frombuffer(msg.data, dtype=np.uint8)
                frame = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
                if frame is not None:
                    sub.on_next(frame)
                    if self._lcm is not None:
                        self._lcm.publish(
                            LCMTopic(f"/{stream_key}", Image),
                            Image.from_opencv(frame, frame_id=stream_key, ts=getattr(msg, "ts", None)),
                        )

            unsub = self._raw_ros.subscribe(RawROSTopic(topic, CompressedImage), on_ros_msg)
            self._unsubs.append(unsub)

            logger.info(f"Subscribed compressed image topic: {topic} -> stream key: {stream_key}")
        return True

    def _start_py310_bridge(self) -> None:
        bridge_python = os.getenv("DIMOS_ROS_BRIDGE_PYTHON", "python3.10")
        bridge_script = Path(__file__).with_name("ros_compressed_image_bridge.py")
        topics_arg = ",".join(self._topics)

        try:
            self._bridge_process = subprocess.Popen(
                [bridge_python, str(bridge_script), "--topics", topics_arg],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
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

        for line in self._bridge_process.stdout:
            payload_raw = line.strip()
            if not payload_raw:
                continue

            try:
                payload = json.loads(payload_raw)
                topic = str(payload["topic"])
                stream_key = _stream_key_from_topic(topic)
                data = base64.b64decode(payload["data_b64"])
            except Exception:
                logger.exception("Failed to parse py3.10 ROS bridge payload")
                continue

            frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is None or stream_key not in self.streams:
                continue

            stamp_sec = int(payload.get("stamp_sec", 0))
            stamp_nsec = int(payload.get("stamp_nsec", 0))
            ts = float(stamp_sec) + float(stamp_nsec) / 1e9 if stamp_sec > 0 else time.time()

            self.streams[stream_key].on_next(frame)
            if self._lcm is not None:
                self._lcm.publish(
                    LCMTopic(f"/{stream_key}", Image),
                    Image.from_opencv(frame, frame_id=stream_key, ts=ts),
                )

    def _read_bridge_stderr(self) -> None:
        if self._bridge_process is None or self._bridge_process.stderr is None:
            return
        for line in self._bridge_process.stderr:
            msg = line.strip()
            if msg:
                logger.info(f"[py3.10_ros_bridge] {msg}")

    def stop(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:
                logger.exception("Failed to unsubscribe ROS camera topic")
        self._unsubs.clear()

        for subject in self.streams.values():
            subject.on_completed()

        if self._bridge_process is not None:
            self._bridge_process.terminate()
            try:
                self._bridge_process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._bridge_process.kill()
            self._bridge_process = None
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=1)
            self._reader_thread = None

        if self._raw_ros is not None:
            self._raw_ros.stop()
            self._raw_ros = None
        if self._lcm is not None:
            self._lcm.stop()
            self._lcm = None


class WebInput(Module):
    _web_interface: RobotWebInterface | None = None
    _thread: Thread | None = None
    _human_transport: pLCMTransport[str] | None = None
    _ros_camera_bridge: _RosCompressedImageBridge | None = None

    @rpc
    def start(self) -> None:
        super().start()

        self._human_transport = pLCMTransport("/human_input")

        compressed_topics = os.getenv(
            "DIMOS_WEB_COMPRESSED_IMAGE_TOPICS",
            "/cam0/image_raw/compressed,/cam1/image_raw/compressed,/cam4/image_raw/compressed,/cam5/image_raw/compressed",
        )
        ros_topics = [topic.strip() for topic in compressed_topics.split(",") if topic.strip()]
        self._ros_camera_bridge = _RosCompressedImageBridge(ros_topics)
        self._ros_camera_bridge.start()

        audio_subject: rx.subject.Subject[AudioEvent] = rx.subject.Subject()

        camera_streams: dict[str, rx.subject.Subject[np.ndarray]] = (
            self._ros_camera_bridge.streams if self._ros_camera_bridge is not None else {}
        )
        self._web_interface = RobotWebInterface(
            port=5555,
            text_streams={"agent_responses": rx.subject.Subject()},
            audio_subject=audio_subject,
            **camera_streams,
        )

        normalizer = AudioNormalizer()

        # Here to prevent unwanted imports in the file.
        from dimos.stream.audio.stt.node_whisper import WhisperNode

        stt_node = WhisperNode()

        # Connect audio pipeline: browser audio → normalizer → whisper
        normalizer.consume_audio(audio_subject.pipe(ops.share()))
        stt_node.consume_audio(normalizer.emit_audio())

        # Subscribe to both text input sources
        # 1. Direct text from web interface
        unsub = self._web_interface.query_stream.subscribe(self._human_transport.publish)
        self.register_disposable(unsub)

        # 2. Transcribed text from STT
        unsub = stt_node.emit_text().subscribe(self._human_transport.publish)
        self.register_disposable(unsub)

        self._thread = Thread(target=self._web_interface.run, daemon=True)
        self._thread.start()

        logger.info("Web interface started at http://localhost:5555")

    @rpc
    def stop(self) -> None:
        if self._web_interface:
            self._web_interface.shutdown()
        if self._thread:
            self._thread.join(timeout=DEFAULT_THREAD_JOIN_TIMEOUT)
        if self._ros_camera_bridge:
            self._ros_camera_bridge.stop()
        if self._human_transport:
            self._human_transport.lcm.stop()
        super().stop()
