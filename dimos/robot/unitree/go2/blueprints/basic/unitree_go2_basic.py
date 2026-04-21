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

import platform
import math
from typing import Any

from dimos.agents.ros_compressed_camera_bridge import RosCompressedCameraBridge
from dimos.constants import DEFAULT_CAPACITY_COLOR_IMAGE
from dimos.core.coordination.blueprints import autoconnect
from dimos.core.global_config import global_config
from dimos.core.transport import pSHMTransport
from dimos.msgs.sensor_msgs.Image import Image
from dimos.protocol.pubsub.impl.lcmpubsub import LCM
from dimos.protocol.service.system_configurator.clock_sync import ClockSyncConfigurator
from dimos.robot.unitree.go2.connection import GO2Connection
from dimos.web.websocket_vis.websocket_vis_module import WebsocketVisModule

# Mac has some issue with high bandwidth UDP, so we use pSHMTransport for color_image
# actually we can use pSHMTransport for all platforms, and for all streams
# TODO need a global transport toggle on blueprints/global config
_mac_transports: dict[tuple[str, type], pSHMTransport[Image]] = {
    ("color_image", Image): pSHMTransport(
        "color_image", default_capacity=DEFAULT_CAPACITY_COLOR_IMAGE
    ),
}

_transports_base = (
    autoconnect() if platform.system() == "Linux" else autoconnect().transports(_mac_transports)
)


def _convert_camera_info(camera_info: Any) -> Any:
    return camera_info.to_rerun(
        image_topic="/world/color_image",
        optical_frame="camera_optical",
    )


def _convert_global_map(grid: Any) -> Any:
    return grid.to_rerun(voxel_size=0.1, mode="boxes")


def _convert_navigation_costmap(grid: Any) -> Any:
    return grid.to_rerun(
        colormap="Accent",
        z_offset=0.015,
        opacity=0.2,
        background="#484981",
    )


def _static_base_link(rr: Any) -> list[Any]:
    return [
        rr.Boxes3D(
            half_sizes=[0.35, 0.155, 0.2],
            colors=[(0, 255, 127)],
            fill_mode="wireframe",
        ),
        rr.Transform3D(parent_frame="tf#/base_link"),
    ]


def _static_cam_pinhole(rr: Any, optical_frame: str) -> list[Any]:
    # Return Pinhole with Transform3D linking to the dynamic optical frame.
    # The optical frame moves with the robot via GO2Connection's dynamic transforms.
    return [
        rr.Pinhole(
            resolution=[640, 480],
            focal_length=[420.0, 420.0],
            principal_point=[320.0, 240.0],
            image_plane_distance=0.5,
        ),
        rr.Transform3D(parent_frame=f"tf#/{optical_frame}"),
    ]


def _static_cam_link_tf(
    rr: Any,
    tx: float,
    ty: float,
    tz: float,
    yaw_deg: float = 0.0,
    rotation_xyzw: list[float] | None = None,
    parent_frame: str = "camera_link",
) -> Any:
    # Place camera link under camera_link and apply either explicit rotation
    # or yaw around Z in robot-like axes.
    if rotation_xyzw is None:
        half = math.radians(yaw_deg) / 2.0
        qz = math.sin(half)
        qw = math.cos(half)
        rotation_xyzw = [0.0, 0.0, qz, qw]
    return rr.Transform3D(
        parent_frame=f"tf#/{parent_frame}",
        translation=[tx, ty, tz],
        rotation=rr.Quaternion(xyzw=rotation_xyzw),
    )


def _static_cam_optical_tf(rr: Any, cam_link_frame: str) -> Any:
    # Same conversion as GO2Connection: camera_link -> camera_optical
    return rr.Transform3D(
        parent_frame=f"tf#/{cam_link_frame}",
        rotation=rr.Quaternion(xyzw=[-0.5, 0.5, -0.5, 0.5]),
    )


def _static_cam0_pinhole(rr: Any) -> list[Any]:
    return _static_cam_pinhole(rr, "cam0_optical")


def _static_cam1_pinhole(rr: Any) -> list[Any]:
    return _static_cam_pinhole(rr, "cam1_optical")


def _static_cam4_pinhole(rr: Any) -> list[Any]:
    return _static_cam_pinhole(rr, "cam4_optical")


def _static_cam5_pinhole(rr: Any) -> list[Any]:
    return _static_cam_pinhole(rr, "cam5_optical")


def _static_cam0_optical_tf(rr: Any) -> Any:
    return _static_cam_optical_tf(rr, "cam0_link")


def _static_cam1_optical_tf(rr: Any) -> Any:
    return _static_cam_optical_tf(rr, "cam1_link")


def _static_cam4_optical_tf(rr: Any) -> Any:
    return _static_cam_optical_tf(rr, "cam4_link")


def _static_cam5_optical_tf(rr: Any) -> Any:
    return _static_cam_optical_tf(rr, "cam5_link")


def _static_cam0_link_tf(rr: Any) -> Any:
    # Rear-left camera: face outward at yaw=+135deg from base_link forward (x-axis).
    return _static_cam_link_tf(
        rr,
        tx=-0.22,
        ty=0.10,
        tz=0.12,
        yaw_deg=135.0,
        parent_frame="base_link",
    )


def _static_cam1_link_tf(rr: Any) -> Any:
    # Rear-right camera: face outward at yaw=-135deg.
    return _static_cam_link_tf(
        rr,
        tx=-0.22,
        ty=-0.10,
        tz=0.12,
        yaw_deg=-135.0,
        parent_frame="base_link",
    )


def _static_cam4_link_tf(rr: Any) -> Any:
    # Front-right camera: face outward at yaw=-45deg.
    return _static_cam_link_tf(
        rr,
        tx=0.22,
        ty=-0.10,
        tz=0.12,
        yaw_deg=-45.0,
        parent_frame="base_link",
    )


def _static_cam5_link_tf(rr: Any) -> Any:
    # Front-left camera: face outward at yaw=+45deg.
    return _static_cam_link_tf(
        rr,
        tx=0.22,
        ty=0.10,
        tz=0.12,
        yaw_deg=45.0,
        parent_frame="base_link",
    )


def _go2_rerun_blueprint() -> Any:
    """Split layout: 4 camera feeds + 3D world view."""
    import rerun as rr
    import rerun.blueprint as rrb

    return rrb.Blueprint(
        rrb.Horizontal(
            rrb.Vertical(
                rrb.Horizontal(
                    rrb.Spatial2DView(origin="world/cam0_colorZ_image", name="cam0 rear-left 135"),
                    rrb.Spatial2DView(origin="world/cam1_colorZ_image", name="cam1 rear-right -135"),
                ),
                rrb.Horizontal(
                    rrb.Spatial2DView(origin="world/cam4_colorZ_image", name="cam4 front-right -45"),
                    rrb.Spatial2DView(origin="world/cam5_colorZ_image", name="cam5 front-left 45"),
                ),
                row_shares=[1, 1],
            ),
            rrb.Spatial3DView(
                origin="world",
                name="3D",
                background=rrb.Background(kind="SolidColor", color=[0, 0, 0]),
                line_grid=rrb.LineGrid3D(
                    plane=rr.components.Plane3D.XY.with_distance(0.5),
                ),
            ),
            column_shares=[2, 2],
        ),
        rrb.TimePanel(state="hidden"),
        rrb.SelectionPanel(state="hidden"),
    )


def _topic_to_entity(topic: Any) -> str:
    topic_str = (getattr(topic, "name", None) or str(topic)).split("#")[0]
    mapping = {
        "/cam0": "world/cam0_colorZ_image",
        "/cam1": "world/cam1_colorZ_image",
        "/cam4": "world/cam4_colorZ_image",
        "/cam5": "world/cam5_colorZ_image",
    }
    return mapping.get(topic_str, f"world{topic_str}")


rerun_config = {
    "blueprint": _go2_rerun_blueprint,
    # any pubsub that supports subscribe_all and topic that supports str(topic)
    # is acceptable here
    "pubsubs": [LCM()],
    "topic_to_entity": _topic_to_entity,
    # Custom converters for specific rerun entity paths
    # Normally all these would be specified in their respectative modules
    # Until this is implemented we have central overrides here
    #
    # This is unsustainable once we move to multi robot etc
    "visual_override": {
        "world/camera_info": _convert_camera_info,
        "world/global_map": _convert_global_map,
        "world/navigation_costmap": _convert_navigation_costmap,
    },
    "max_hz": {
        "world/global_map": 5,  # publishes at ~7.8 Hz
        "world/color_image": 10,  # publishes at ~14 Hz
        "world/global_costmap": 5,  # publishes at ~7.6 Hz
        "world/cam0_colorZ_image": 15,
        "world/cam1_colorZ_image": 15,
        "world/cam4_colorZ_image": 15,
        "world/cam5_colorZ_image": 15,
    },
    # slapping a go2 shaped box on top of tf/base_link
    "static": {
        "world/tf/base_link": _static_base_link,
        "world/cam0_colorZ_image": _static_cam0_pinhole,
        "world/cam1_colorZ_image": _static_cam1_pinhole,
        "world/cam4_colorZ_image": _static_cam4_pinhole,
        "world/cam5_colorZ_image": _static_cam5_pinhole,
    },
}


if global_config.viewer == "foxglove":
    from dimos.robot.foxglove_bridge import FoxgloveBridge

    with_vis = autoconnect(
        _transports_base,
        FoxgloveBridge.blueprint(shm_channels=["/color_image#sensor_msgs.Image"]),
    )
elif global_config.viewer.startswith("rerun"):
    from dimos.visualization.rerun.bridge import RerunBridgeModule, _resolve_viewer_mode

    with_vis = autoconnect(
        _transports_base,
        RerunBridgeModule.blueprint(viewer_mode=_resolve_viewer_mode(), **rerun_config),
    )
else:
    with_vis = _transports_base

unitree_go2_basic = (
    autoconnect(
        with_vis,
        GO2Connection.blueprint(),
        RosCompressedCameraBridge.blueprint(),
        WebsocketVisModule.blueprint(),
    )
    .global_config(n_workers=4, robot_model="unitree_go2")
    .configurators(ClockSyncConfigurator())
)

__all__ = [
    "unitree_go2_basic",
]
