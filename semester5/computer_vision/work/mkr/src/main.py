"""MKR task 3: count coins in a digital image by geometric features."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


# Tunable parameters of the geometric detector.
CLAHE_CLIP_LIMIT = 2.0
CLAHE_GRID_SIZE = (8, 8)
GAUSSIAN_KERNEL = (5, 5)
GAUSSIAN_SIGMA = 1.2
CANNY_LOW = 50
CANNY_HIGH = 120
HOUGH_DP = 1.0
MIN_CENTER_DISTANCE = 28
HOUGH_EDGE_THRESHOLD = 90
HOUGH_ACCUMULATOR_THRESHOLD = 26
MIN_RADIUS = 12
MAX_RADIUS = 30


@dataclass(frozen=True)
class DetectionResult:
    circles: np.ndarray
    enhanced: np.ndarray
    edges: np.ndarray
    overlay: np.ndarray


def load_grayscale(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise FileNotFoundError(f"Cannot read image: {path}")
    return image


def preprocess(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Normalize local contrast, suppress texture noise and build an edge map."""
    clahe = cv2.createCLAHE(
        clipLimit=CLAHE_CLIP_LIMIT,
        tileGridSize=CLAHE_GRID_SIZE,
    )
    enhanced = clahe.apply(image)
    blurred = cv2.GaussianBlur(enhanced, GAUSSIAN_KERNEL, GAUSSIAN_SIGMA)
    edges = cv2.Canny(blurred, CANNY_LOW, CANNY_HIGH)
    return blurred, edges


def remove_overlaps(circles: np.ndarray) -> np.ndarray:
    """Keep one circle when two candidates describe the same physical coin."""
    if circles.size == 0:
        return np.empty((0, 3), dtype=np.int32)

    accepted: list[np.ndarray] = []
    # Larger candidates are considered first because their circumference is
    # supported by more edge pixels and is usually more stable.
    for candidate in circles[np.argsort(-circles[:, 2])]:
        x, y, radius = candidate
        if all(np.hypot(x - ax, y - ay) >= 0.65 * (radius + ar)
               for ax, ay, ar in accepted):
            accepted.append(candidate)
    return np.asarray(accepted, dtype=np.int32)


def order_by_rows(circles: np.ndarray) -> list[list[int]]:
    """Return circles from top to bottom and left to right within each row."""
    if circles.size == 0:
        return []
    rows: list[list[list[int]]] = []
    for circle in sorted(circles.tolist(), key=lambda c: c[1]):
        if not rows:
            rows.append([circle])
            continue
        mean_y = float(np.mean([item[1] for item in rows[-1]]))
        tolerance = 1.5 * float(np.median([item[2] for item in rows[-1]]))
        if abs(circle[1] - mean_y) <= tolerance:
            rows[-1].append(circle)
        else:
            rows.append([circle])
    return [circle for row in rows for circle in sorted(row, key=lambda c: c[0])]


def detect_coins(image: np.ndarray) -> DetectionResult:
    """Detect circular objects using the gradient Hough transform."""
    blurred, edges = preprocess(image)
    raw = cv2.HoughCircles(
        blurred,
        cv2.HOUGH_GRADIENT,
        dp=HOUGH_DP,
        minDist=MIN_CENTER_DISTANCE,
        param1=HOUGH_EDGE_THRESHOLD,
        param2=HOUGH_ACCUMULATOR_THRESHOLD,
        minRadius=MIN_RADIUS,
        maxRadius=MAX_RADIUS,
    )
    circles = (
        np.empty((0, 3), dtype=np.int32)
        if raw is None
        else np.rint(raw[0]).astype(np.int32)
    )
    circles = remove_overlaps(circles)

    overlay = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    for index, (x, y, radius) in enumerate(order_by_rows(circles), start=1):
        cv2.circle(overlay, (x, y), radius, (0, 215, 255), 2, cv2.LINE_AA)
        cv2.circle(overlay, (x, y), 2, (0, 0, 255), -1, cv2.LINE_AA)
        cv2.putText(
            overlay,
            str(index),
            (x - 7, y + 5),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (20, 20, 20),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            overlay,
            str(index),
            (x - 7, y + 5),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )

    cv2.rectangle(overlay, (4, 4), (143, 30), (0, 0, 0), -1)
    cv2.putText(
        overlay,
        f"Detected: {len(circles)}",
        (10, 23),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (255, 255, 255),
        1,
        cv2.LINE_AA,
    )
    return DetectionResult(circles, blurred, edges, overlay)


def make_validation_images(image: np.ndarray) -> dict[str, np.ndarray]:
    """Create deterministic image degradations for repeatable verification."""
    rng = np.random.default_rng(41)
    width = image.shape[1]
    illumination = np.linspace(0.65, 1.25, width, dtype=np.float32)[None, :]
    noise = rng.normal(0, 8, image.shape)
    return {
        "original": image,
        "darkened": cv2.convertScaleAbs(image, alpha=0.70, beta=-10),
        "brightened": cv2.convertScaleAbs(image, alpha=1.15, beta=15),
        "gaussian_noise": np.clip(image.astype(np.float32) + noise, 0, 255).astype(np.uint8),
        "uneven_light": np.clip(image.astype(np.float32) * illumination, 0, 255).astype(np.uint8),
        "blurred": cv2.GaussianBlur(image, (5, 5), 2.0),
    }


def label_panel(image: np.ndarray, title: str) -> np.ndarray:
    panel = cv2.copyMakeBorder(image, 32, 0, 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    cv2.putText(panel, title, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (25, 25, 25), 1, cv2.LINE_AA)
    return panel


def build_montage(items: list[tuple[str, np.ndarray]], columns: int = 3) -> np.ndarray:
    panels = []
    for title, image in items:
        color = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        panels.append(label_panel(color, title))

    while len(panels) % columns:
        panels.append(np.full_like(panels[0], 255))
    rows = [cv2.hconcat(panels[i:i + columns]) for i in range(0, len(panels), columns)]
    return cv2.vconcat(rows)


def save_circle_table(path: Path, circles: np.ndarray) -> None:
    ordered = order_by_rows(circles)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["id", "center_x_px", "center_y_px", "radius_px", "area_px2"])
        for index, (x, y, radius) in enumerate(ordered, start=1):
            writer.writerow([index, x, y, radius, f"{np.pi * radius ** 2:.2f}"])


def run(input_path: Path, output_dir: Path, expected_count: int | None) -> int:
    output_dir.mkdir(parents=True, exist_ok=True)
    image = load_grayscale(input_path)
    variants = make_validation_images(image)

    validation_rows: list[dict[str, str | int | float]] = []
    montage_items: list[tuple[str, np.ndarray]] = []
    original_result: DetectionResult | None = None

    for name, variant in variants.items():
        result = detect_coins(variant)
        if name == "original":
            original_result = result
        count = len(result.circles)
        absolute_error = "" if expected_count is None else abs(count - expected_count)
        accuracy = "" if expected_count is None else 100.0 * (1.0 - abs(count - expected_count) / expected_count)
        validation_rows.append({
            "variant": name,
            "detected": count,
            "expected": "" if expected_count is None else expected_count,
            "absolute_error": absolute_error,
            "accuracy_percent": "" if accuracy == "" else f"{accuracy:.2f}",
        })
        montage_items.append((f"{name}: {count}", result.overlay))
        cv2.imwrite(str(output_dir / f"detected_{name}.png"), result.overlay)

    assert original_result is not None
    cv2.imwrite(str(output_dir / "01_original.png"), image)
    cv2.imwrite(str(output_dir / "02_preprocessed.png"), original_result.enhanced)
    cv2.imwrite(str(output_dir / "03_edges.png"), original_result.edges)
    cv2.imwrite(str(output_dir / "04_detected.png"), original_result.overlay)
    cv2.imwrite(str(output_dir / "05_validation_montage.png"), build_montage(montage_items))
    save_circle_table(output_dir / "objects.csv", original_result.circles)

    with (output_dir / "validation.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=validation_rows[0].keys())
        writer.writeheader()
        writer.writerows(validation_rows)

    counts = [int(row["detected"]) for row in validation_rows]
    with (output_dir / "summary.txt").open("w", encoding="utf-8") as file:
        file.write(f"Detected on original: {counts[0]}\n")
        file.write(f"Validation counts: {counts}\n")
        if expected_count is not None:
            mean_accuracy = np.mean([
                float(row["accuracy_percent"]) for row in validation_rows
            ])
            file.write(f"Expected: {expected_count}\n")
            file.write(f"Mean accuracy: {mean_accuracy:.2f}%\n")

    print(f"Detected objects: {counts[0]}")
    print(f"Validation counts: {counts}")
    return counts[0]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("data/coins.png"))
    parser.add_argument("--output", type=Path, default=Path("results"))
    parser.add_argument("--expected", type=int, default=24)
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    run(args.input, args.output, args.expected)
