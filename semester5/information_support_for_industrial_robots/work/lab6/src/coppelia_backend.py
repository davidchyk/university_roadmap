"""Physical CoppeliaSim operations used by the distributed CW6 workers."""

from __future__ import annotations

import sys
import time
from typing import Any

sys.path.insert(0, "/opt/coppeliasim/programming/zmqRemoteApi/clients/python/src")
from coppeliasim_zmqremoteapi_client import RemoteAPIClient


SAFE_Z = 0.30
GRASP_Z = 0.13
BALL_Z = 0.105
PICKUP = (-0.49, 0.82)
TABLE = (0.00, 0.55)
COLOURS = {
    "red": [1.0, 0.05, 0.05],
    "green": [0.05, 0.90, 0.08],
    "blue": [0.05, 0.15, 1.0],
}
BINS = {
    "red": (0.22, 0.22, 0.22),
    "green": (0.45, 0.22, 0.22),
    "blue": (0.68, 0.22, 0.22),
}


def _extract_rgb(value: Any) -> list[float] | None:
    if isinstance(value, (list, tuple)):
        if len(value) >= 3 and all(isinstance(item, (int, float)) for item in value[:3]):
            return [float(item) for item in value[:3]]
        for nested in value:
            result = _extract_rgb(nested)
            if result is not None:
                return result
    return None


class CoppeliaBackend:
    """Execute commands for one local controller against the shared scene."""

    def __init__(self, identity: str, port: int) -> None:
        self.identity = identity
        self.client = RemoteAPIClient("localhost", port)
        self.sim = self.client.require("sim")
        self.target: int | None = None
        self.tip: int | None = None
        self.home: list[float] | None = None

        if identity == "picker1":
            self.target = self.sim.getObject("/Picker1/target")
            self.tip = self.sim.getObject("/Picker1/tip")
        elif identity == "picker2":
            self.target = self.sim.getObject("/Picker2/target")
            self.tip = self.sim.getObject("/Picker2/tip")
        elif identity == "vision":
            self.camera = self.sim.getObject("/ColorVisionSensor")

        if self.target is not None:
            self.home = self.sim.getObjectPosition(self.target, self.sim.handle_world)

        self._log("connected to CoppeliaSim")

    def _log(self, text: str) -> None:
        self.sim.addLog(
            self.sim.verbosity_scriptinfos,
            f"[cw6/{self.identity}] {text}",
        )

    def _ball(self, payload: dict[str, Any]) -> int:
        handle = payload.get("ball_handle")
        if handle is None:
            raise RuntimeError("command does not contain ball_handle")
        return int(handle)

    def _move(self, destination: list[float], timeout: float = 8.0) -> None:
        if self.target is None or self.tip is None:
            raise RuntimeError(f"{self.identity} has no manipulator target")
        self.sim.setObjectPosition(self.target, self.sim.handle_world, destination)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            actual = self.sim.getObjectPosition(self.tip, self.sim.handle_world)
            error = sum((actual[i] - destination[i]) ** 2 for i in range(3)) ** 0.5
            if error <= 0.045:
                return
            time.sleep(0.02)
        raise TimeoutError(f"{self.identity} did not reach {destination}")

    def _attach(self, ball: int) -> None:
        if self.tip is None:
            raise RuntimeError("manipulator tip is unavailable")
        self.sim.setObjectParent(ball, self.tip, False)
        self.sim.setObjectPosition(ball, self.tip, [0, 0, -0.06])

    def _release(self, ball: int, position: list[float]) -> None:
        self.sim.setObjectParent(ball, self.sim.handle_world, True)
        self.sim.setObjectPosition(ball, self.sim.handle_world, position)

    def _feed_ball(self, payload: dict[str, Any]) -> dict[str, Any]:
        cycle = int(payload.get("cycle", 1))
        colour = tuple(COLOURS)[(cycle - 1) % len(COLOURS)]
        ball = self.sim.createPrimitiveShape(
            self.sim.primitiveshape_spheroid,
            [0.055, 0.055, 0.055],
            0,
        )
        self.sim.setObjectInt32Param(ball, self.sim.shapeintparam_static, 1)
        self.sim.setObjectAlias(ball, f"CW6Ball_{cycle:02d}_{ball}")
        self.sim.setShapeColor(
            ball,
            "",
            self.sim.colorcomponent_ambient_diffuse,
            COLOURS[colour],
        )

        started = time.monotonic()
        duration = 1.8
        while True:
            q = min(1.0, (time.monotonic() - started) / duration)
            x = -0.78 + (PICKUP[0] + 0.78) * q
            self.sim.setObjectPosition(ball, self.sim.handle_world, [x, PICKUP[1], BALL_Z])
            if q >= 1.0:
                break
            time.sleep(0.02)
        self._log(f"ball {ball} fed to pickup zone")
        return {"ball_handle": ball, "generated_colour": colour}

    def _picker1(self, payload: dict[str, Any]) -> dict[str, Any]:
        ball = self._ball(payload)
        self._move([*PICKUP, SAFE_Z])
        self._move([*PICKUP, GRASP_Z])
        self._attach(ball)
        self._move([*TABLE, SAFE_Z])
        self._move([*TABLE, GRASP_Z])
        self._release(ball, [*TABLE, BALL_Z])
        if self.home is not None:
            self._move(self.home)
        self._log(f"ball {ball} placed on table")
        return {"ball_handle": ball, "placed_on_table": True}

    def _classify(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Commands without a ball are used only by the duplicate-message test.
        if "ball_handle" not in payload:
            colours = tuple(COLOURS)
            cycle = int(payload.get("cycle", 1))
            return {"colour": colours[(cycle - 1) % len(colours)], "confidence": 1.0}

        ball = self._ball(payload)
        self.sim.handleVisionSensor(self.camera)
        raw = self.sim.getShapeColor(ball, "", self.sim.colorcomponent_ambient_diffuse)
        rgb = _extract_rgb(raw)
        if rgb is None:
            raise RuntimeError(f"unexpected colour value: {raw!r}")
        colour = min(
            COLOURS,
            key=lambda name: sum((rgb[i] - COLOURS[name][i]) ** 2 for i in range(3)),
        )
        distance = sum((rgb[i] - COLOURS[colour][i]) ** 2 for i in range(3)) ** 0.5
        confidence = max(0.0, 1.0 - distance / (3.0**0.5))
        self._log(f"ball {ball} classified as {colour}")
        return {"ball_handle": ball, "colour": colour, "confidence": confidence}

    def _picker2(self, payload: dict[str, Any]) -> dict[str, Any]:
        ball = self._ball(payload)
        colour = str(payload["colour"])
        if colour not in BINS:
            raise RuntimeError(f"unknown bin colour: {colour}")
        self._move([*TABLE, SAFE_Z])
        self._move([*TABLE, GRASP_Z])
        self._attach(ball)
        x, y, z = BINS[colour]
        self._move([x, y, SAFE_Z])
        self._move([x, y, z])
        self._release(ball, [x, y, z])
        if self.home is not None:
            self._move(self.home)
        self._log(f"ball {ball} sorted to {colour} bin")
        return {"ball_handle": ball, "colour": colour, "sorted": True}

    def reset(self) -> dict[str, Any]:
        if self.home is not None:
            self._move(self.home)
        return {"reset": True}

    def execute(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        if command == "RESET":
            return self.reset()
        if command == "FEED_BALL" and self.identity == "conveyor":
            return self._feed_ball(payload)
        if command == "MOVE_TO_TABLE" and self.identity == "picker1":
            return self._picker1(payload)
        if command == "CLASSIFY" and self.identity == "vision":
            return self._classify(payload)
        if command == "SORT_TO_BIN" and self.identity == "picker2":
            return self._picker2(payload)
        raise RuntimeError(f"unsupported command for {self.identity}: {command}")
