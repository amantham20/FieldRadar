"""Turns a bumper's bounding box into a position on the floor.

Frames follow WPILib: x forward, y left, z up, angles counter-clockwise.
Camera pixels follow OpenCV: u right, v down.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .config import Mount, Tracking

# Columns: where the optical right, down and forward axes point in x-forward/y-left/z-up.
_OPTICAL = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]])


# OpenCV's default stops too early for wide lenses.
_UNDISTORT = (cv2.TERM_CRITERIA_MAX_ITER | cv2.TERM_CRITERIA_EPS, 50, 1e-9)


def rotation(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """Rotation from camera body to robot, in degrees, matching WPILib's Rotation3d."""
    r, p, y = math.radians(roll), math.radians(pitch), math.radians(yaw)
    rx = np.array([[1, 0, 0], [0, math.cos(r), -math.sin(r)], [0, math.sin(r), math.cos(r)]])
    ry = np.array([[math.cos(p), 0, math.sin(p)], [0, 1, 0], [-math.sin(p), 0, math.cos(p)]])
    rz = np.array([[math.cos(y), -math.sin(y), 0], [math.sin(y), math.cos(y), 0], [0, 0, 1]])
    return rz @ ry @ rx


@dataclass
class Lens:
    """Camera intrinsics at the pipeline's resolution."""

    matrix: np.ndarray
    distortion: np.ndarray | None = None

    @classmethod
    def from_fov(cls, resolution: tuple[int, int], hfov: float) -> "Lens":
        w, h = resolution
        f = w / 2 / math.tan(math.radians(hfov) / 2)
        return cls(np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]]))

    def rays(self, pixels: np.ndarray) -> np.ndarray:
        """Unit-depth optical rays for an (N, 2) array of pixels."""
        pts = np.asarray(pixels, float).reshape(-1, 1, 2)
        flat = cv2.undistortPoints(pts, self.matrix, self.distortion, criteria=_UNDISTORT)
        flat = flat.reshape(-1, 2)
        return np.column_stack([flat, np.ones(len(flat))])


@dataclass
class Sighting:
    """One robot seen in one frame, in robot-relative floor coordinates."""

    position: np.ndarray  # robot centre, (x, y) metres
    covariance: np.ndarray
    box: tuple[float, float, float, float]  # u0, v0, u1, v1 in pipeline pixels
    alliance: str | None
    confidence: float


class CameraModel:
    """Projects between pixels and the floor for one mounted camera."""

    def __init__(self, mount: Mount, resolution: tuple[int, int], lens: Lens):
        self.resolution = resolution
        self.lens = lens
        self.origin = np.array([mount.x, mount.y, mount.z])
        self.to_robot = rotation(mount.roll, mount.pitch, mount.yaw) @ _OPTICAL

    def locate(self, box, cfg: Tracking) -> tuple[np.ndarray, np.ndarray] | None:
        """Robot centre and covariance for a bumper box, or None if it can't be ranged.

        A bumper's edges sit at known heights, so the ray through one meets that height at
        exactly one distance. The error is mostly along the line of sight, and grows with the
        square of distance.
        """
        u0, v0, u1, v1 = box
        width, height = self.resolution
        edge = 3 * cfg.pixel_noise  # a cut box may stop this far short of the image border
        cut_left, cut_right = u0 <= edge, u1 >= width - 1 - edge
        cut_low = v1 >= height - 1 - edge
        # Up close the lower edge drops out of view, leaving the upper one. Boxes drawn around
        # a whole robot are too tall for that: their upper edge is not the bumper.
        use_top = cut_low and v0 > 2 and v1 - v0 < 0.6 * (u1 - u0)
        edge_height = cfg.bumper_top if use_top else cfg.bumper_bottom
        drop = self.origin[2] - edge_height

        middle = (u0 + u1) / 2
        v = v0 if use_top else v1
        rays = self.lens.rays([[middle, v], [u0, v], [u1, v]]) @ self.to_robot.T
        slopes = -rays[:, 2] / np.hypot(rays[:, 0], rays[:, 1])  # tangent of angle below level
        if slopes[0] <= 1e-3:
            return None  # at or above the horizon: not a robot on the floor
        reach = drop / slopes[0]
        if reach > cfg.max_range:
            return None
        bearing = math.atan2(rays[0, 1], rays[0, 0])
        toward = np.array([math.cos(bearing), math.sin(bearing)])
        # Our own bumper hides its lower edge, so its box ends at the upper one.
        nearest = (self.origin[2] - cfg.bumper_top) / slopes[0]
        if np.linalg.norm(self.origin[:2] + toward * nearest) < cfg.robot_radius + 0.02:
            return None  # that is our own bumper

        # Bearings of the box's sides, relative to its middle. Left is positive.
        left, right = (
            math.remainder(math.atan2(r[1], r[0]) - bearing, math.tau) for r in rays[1:]
        )
        radius, half = cfg.robot_radius, math.tan((left - right) / 2)
        if cut_left or cut_right:
            # Work from the side that is visible, assuming a robot of typical size.
            depth = 0.5 * radius if use_top else 1.2 * radius
            side = math.atan(1.2 * radius / (reach + depth))
            if cut_left and not cut_right:
                bearing += max(0.0, right + side)
            elif cut_right and not cut_left:
                bearing += min(0.0, left - side)
        elif use_top:
            # The top edge peaks at the robot's sides. Face-on, those are a full radius in front
            # of its centre; corner-on they are level with it, and the robot looks 41% wider.
            turned = (reach * half / radius - 1) / 0.41
            depth = radius * (1 - min(max(turned, 0.0), 1.0))
        else:
            # A square robot's centre is half its apparent width behind its nearest point,
            # whichever way it is turned.
            depth = reach * half / max(1 - half, 0.1)
            depth = min(max(depth, 0.8 * radius), 1.5 * radius)

        focal = self.lens.matrix[1, 1]
        angle_noise = math.hypot(cfg.pixel_noise / focal, math.radians(cfg.tilt_noise))
        along = math.hypot(reach**2 / drop * (1 + slopes[0] ** 2) * angle_noise, 0.08)
        across = math.hypot(reach * angle_noise, 0.08)
        if cut_left or cut_right:
            along, across = max(along, 0.20), max(across, 0.25)
        if use_top:
            along = max(along, 0.15)
        elif cut_low:
            along = max(along, 0.35)  # nearer than this, by an unknown amount
        if cut_low:
            # When less than a robot's width shows, the rest may be to either side of it.
            across = math.hypot(across, max(0.0, 1.2 * radius - reach * half))

        toward = np.array([math.cos(bearing), math.sin(bearing)])
        basis = np.column_stack([toward, [-toward[1], toward[0]]])
        position = self.origin[:2] + toward * (reach + depth)
        return position, basis @ np.diag([along**2, across**2]) @ basis.T

    def project(self, points: np.ndarray) -> np.ndarray:
        """Pixels for (N, 3) robot-frame points; rows behind the camera become NaN."""
        optical = (np.asarray(points, float) - self.origin) @ self.to_robot
        out = np.full((len(optical), 2), np.nan)
        ahead = optical[:, 2] > 0.05
        if ahead.any():
            pix, _ = cv2.projectPoints(
                optical[ahead], np.zeros(3), np.zeros(3), self.lens.matrix, self.lens.distortion
            )
            out[ahead] = pix.reshape(-1, 2)
        return out


def to_field(pose, position, covariance=None):
    """Moves a robot-relative point (and covariance) into the frame of pose (x, y, heading)."""
    c, s = math.cos(pose[2]), math.sin(pose[2])
    rot = np.array([[c, -s], [s, c]])
    moved = rot @ position + np.asarray(pose[:2])
    return moved if covariance is None else (moved, rot @ covariance @ rot.T)
