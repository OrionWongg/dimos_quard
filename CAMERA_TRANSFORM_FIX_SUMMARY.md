# Camera Transform Fix Summary

## Problem
The 4 multi-camera feeds (cam0, cam1, cam4, cam5) in the Go2 robot's 3D Rerun visualization were not following the robot's movement. When the robot moved, the camera transforms remained fixed at their original positions instead of moving with the `base_link`.

## Root Causes

1. **Incorrect frame IDs in RosCompressedCameraBridge**: Images were published with `frame_id="cam0"` but the transform hierarchy expected `frame_id="cam0_optical"`.

2. **Static transforms in blueprint**: Camera transforms (cam_link, cam_optical) were only defined once at startup and never updated as the robot moved.

3. **Missing transform chain**: The images weren't explicitly linked to their optical frame parents in Rerun, breaking the frame hierarchy.

## Solution

### 1. Updated RosCompressedCameraBridge ([ros_compressed_camera_bridge.py](dimos/agents/ros_compressed_camera_bridge.py#L346))
Changed the image frame_id from camera name to optical frame name:
```python
# Before:
Image.from_opencv(frame, frame_id=stream_key, ts=ts)  # frame_id="cam0"

# After:
optical_frame_id = f"{stream_key}_optical"  # Convert to "cam0_optical"
Image.from_opencv(frame, frame_id=optical_frame_id, ts=ts)
```

### 2. Added Dynamic Camera Transforms in GO2Connection ([connection.py](dimos/robot/unitree/go2/connection.py#L270-L360))
Modified `_odom_to_tf()` to publish all 4 camera transforms dynamically on every odometry update:
- `base_link → cam0_link` (translation: -0.22, 0.10, 0.12; rotation: yaw 135°)
- `cam0_link → cam0_optical` (rotation: camera optical frame conversion)
- Same for cam1, cam4, cam5 with position-specific offsets and yaw angles

These transforms now move with `base_link` as the robot moves.

### 3. Restored Image-to-Frame Linking in Blueprint ([unitree_go2_basic.py](dimos/robot/unitree/go2/blueprints/basic/unitree_go2_basic.py#L75-L88))
Added `Transform3D(parent_frame=...)` to each camera image entity to explicitly link them to their optical frames:
```python
def _static_cam_pinhole(rr: Any, optical_frame: str) -> list[Any]:
    return [
        rr.Pinhole(...),
        rr.Transform3D(parent_frame=f"tf#/{optical_frame}"),  # Links image to frame
    ]
```

## Result

**Complete transform chain:**
```
world/base_link (moves with odometry)
    ↓ dynamic transforms
world/tf/cam0_link
    ↓ dynamic transforms
world/tf/cam0_optical
    ↓ image parent link
world/cam0_colorZ_image ← Image updates follow robot movement
```

When the robot moves:
- ✅ `base_link` updates via odometry
- ✅ All camera transforms (cam_link, cam_optical) update dynamically
- ✅ Images stay properly positioned relative to the robot
- ✅ All 4 cameras maintain correct 3D positions in visualization

## Files Modified

1. **[dimos/agents/ros_compressed_camera_bridge.py](dimos/agents/ros_compressed_camera_bridge.py)**
   - Line 346: Updated frame_id mapping from camera name to optical frame name

2. **[dimos/robot/unitree/go2/connection.py](dimos/robot/unitree/go2/connection.py)**
   - Lines 270-360: Added dynamic camera transforms for cam0, cam1, cam4, cam5

3. **[dimos/robot/unitree/go2/blueprints/basic/unitree_go2_basic.py](dimos/robot/unitree/go2/blueprints/basic/unitree_go2_basic.py)**
   - Lines 75-88: Restored Transform3D parent frame links for camera pinholes
   - Lines 272-278: Static dict includes pinhole entries for all 4 cameras

## No Changes to Original Camera
- `world/color_image` and its transforms (from GO2Connection's primary camera) remain unchanged
- Only cam0, cam1, cam4, cam5 from RosCompressedCameraBridge were modified
