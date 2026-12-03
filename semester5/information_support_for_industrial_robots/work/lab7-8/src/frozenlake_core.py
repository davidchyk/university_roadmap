"""Shared FrozenLake model, policies, simulation and plotting utilities."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import gymnasium as gym
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


MAP_LAYOUT = (
    "SFFFFF",
    "FFHFFF",
    "FFFFHF",
    "FHFFFF",
    "FFFHFF",
    "FFFFFG",
)
N = len(MAP_LAYOUT)
N_STATES = N * N
N_ACTIONS = 4
START_STATE = 0
GOAL_STATE = next(
    row * N + col
    for row, line in enumerate(MAP_LAYOUT)
    for col, symbol in enumerate(line)
    if symbol == "G"
)
HOLE_STATES = tuple(
    row * N + col
    for row, line in enumerate(MAP_LAYOUT)
    for col, symbol in enumerate(line)
    if symbol == "H"
)
TERMINAL_STATES = (*HOLE_STATES, GOAL_STATE)
ACTION_SYMBOLS = np.array(["←", "↓", "→", "↑"])
ACTION_NAMES = ("LEFT", "DOWN", "RIGHT", "UP")
MAX_STEPS = 100
SEED = 317


def make_env(max_steps: int = MAX_STEPS):
    """Create the common slippery FrozenLake environment."""

    return gym.make(
        "FrozenLake-v1",
        desc=list(MAP_LAYOUT),
        is_slippery=True,
        max_episode_steps=max_steps,
    )


def transition_arrays(env) -> tuple[np.ndarray, np.ndarray]:
    """Return action-conditioned transition and expected-reward arrays."""

    p = np.zeros((N_ACTIONS, N_STATES, N_STATES), dtype=float)
    r = np.zeros((N_ACTIONS, N_STATES), dtype=float)
    model = env.unwrapped.P
    for state in range(N_STATES):
        for action in range(N_ACTIONS):
            for probability, next_state, reward, _terminated in model[state][action]:
                p[action, state, next_state] += probability
                r[action, state] += probability * reward
    return p, r


def uniform_policy() -> np.ndarray:
    return np.full((N_STATES, N_ACTIONS), 1.0 / N_ACTIONS)


def deterministic_policy() -> np.ndarray:
    """A hand-written policy: recover to the top, then use the safe rim route."""

    actions = np.zeros(N_STATES, dtype=int)
    for state in range(N_STATES):
        row, col = divmod(state, N)
        if state in TERMINAL_STATES:
            actions[state] = 0
        elif row == 0 and col < N - 1:
            actions[state] = 2  # right along the upper boundary
        elif col == N - 1:
            actions[state] = 1  # down along the right boundary
        else:
            actions[state] = 3  # return to the upper boundary
    return np.eye(N_ACTIONS)[actions]


def policy_transition_reward(
    policy: np.ndarray, p_actions: np.ndarray, r_actions: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    transition = np.einsum("sa,asj->sj", policy, p_actions)
    reward = np.einsum("sa,as->s", policy, r_actions)
    return transition, reward


def exact_policy_value(
    policy: np.ndarray,
    p_actions: np.ndarray,
    r_actions: np.ndarray,
    gamma: float,
) -> tuple[np.ndarray, np.ndarray]:
    transition, reward = policy_transition_reward(policy, p_actions, r_actions)
    values = np.linalg.solve(np.eye(N_STATES) - gamma * transition, reward)
    q_values = r_actions.T + gamma * np.einsum("asj,j->sa", p_actions, values)
    return values, q_values


def state_distributions(
    transition: np.ndarray, steps: Iterable[int]
) -> dict[int, np.ndarray]:
    requested = sorted(set(steps))
    distribution = np.zeros(N_STATES)
    distribution[START_STATE] = 1.0
    result = {0: distribution.copy()} if 0 in requested else {}
    for step in range(1, max(requested) + 1):
        distribution = distribution @ transition
        if step in requested:
            result[step] = distribution.copy()
    return result


def theoretical_outcomes(transition: np.ndarray, horizon: int) -> dict[str, float]:
    distribution = state_distributions(transition, [horizon])[horizon]
    success = float(distribution[GOAL_STATE])
    hole = float(distribution[list(HOLE_STATES)].sum())
    return {"success": success, "hole": hole, "truncated": 1.0 - success - hole}


def select_action(policy: np.ndarray, state: int, rng: np.random.Generator) -> int:
    return int(rng.choice(N_ACTIONS, p=policy[state]))


def simulate_policy(
    policy: np.ndarray,
    episodes: int,
    gamma: float,
    seed: int = SEED,
    max_steps: int = MAX_STEPS,
) -> tuple[dict[str, float], list[float], list[int]]:
    env = make_env(max_steps)
    rng = np.random.default_rng(seed)
    successes = holes = truncations = 0
    returns: list[float] = []
    lengths: list[int] = []
    for episode in range(episodes):
        state, _ = env.reset(seed=seed + episode)
        total = 0.0
        discount = 1.0
        for step in range(max_steps):
            action = select_action(policy, state, rng)
            next_state, reward, terminated, truncated, _ = env.step(action)
            total += discount * float(reward)
            discount *= gamma
            state = next_state
            if terminated or truncated:
                if terminated and reward > 0:
                    successes += 1
                elif terminated:
                    holes += 1
                else:
                    truncations += 1
                lengths.append(step + 1)
                break
        returns.append(total)
    env.close()
    metrics = {
        "success": successes / episodes,
        "hole": holes / episodes,
        "truncated": truncations / episodes,
        "mean_discounted_return": float(np.mean(returns)),
        "mean_length": float(np.mean(lengths)),
    }
    return metrics, returns, lengths


def random_argmax(values: np.ndarray, rng: np.random.Generator) -> int:
    candidates = np.flatnonzero(np.isclose(values, np.max(values)))
    return int(candidates[int(rng.integers(len(candidates)))])


def greedy_actions(q_values: np.ndarray) -> np.ndarray:
    return np.argmax(q_values, axis=1)


def actions_to_policy(actions: np.ndarray) -> np.ndarray:
    return np.eye(N_ACTIONS)[actions]


def _cell_colour(symbol: str) -> str:
    return {"S": "#b7e4c7", "G": "#ffe066", "H": "#ffb3b3"}.get(symbol, "#dbeafe")


def plot_map(path: Path, title: str = "Власна карта FrozenLake 6×6") -> None:
    fig, ax = plt.subplots(figsize=(6.6, 6.2))
    for row, line in enumerate(MAP_LAYOUT):
        for col, symbol in enumerate(line):
            state = row * N + col
            rect = plt.Rectangle((col, N - 1 - row), 1, 1, facecolor=_cell_colour(symbol), edgecolor="#334155")
            ax.add_patch(rect)
            ax.text(col + 0.5, N - 1 - row + 0.60, symbol, ha="center", va="center", fontsize=14, weight="bold")
            ax.text(col + 0.5, N - 1 - row + 0.27, str(state), ha="center", va="center", fontsize=9, color="#475569")
    ax.set(xlim=(0, N), ylim=(0, N), aspect="equal", title=title)
    ax.axis("off")
    fig.tight_layout()
    fig.savefig(path, dpi=220, bbox_inches="tight")
    plt.close(fig)


def plot_policy(
    policy: np.ndarray,
    path: Path,
    title: str,
    values: np.ndarray | None = None,
) -> None:
    actions = np.argmax(policy, axis=1)
    fig, ax = plt.subplots(figsize=(6.7, 6.2))
    for row, line in enumerate(MAP_LAYOUT):
        for col, symbol in enumerate(line):
            state = row * N + col
            y = N - 1 - row
            rect = plt.Rectangle((col, y), 1, 1, facecolor=_cell_colour(symbol), edgecolor="#334155")
            ax.add_patch(rect)
            if state not in TERMINAL_STATES:
                ax.text(col + 0.5, y + 0.58, ACTION_SYMBOLS[actions[state]], ha="center", va="center", fontsize=22, color="#b91c1c", weight="bold")
            else:
                ax.text(col + 0.5, y + 0.58, symbol, ha="center", va="center", fontsize=15, weight="bold")
            label = f"s={state}"
            if values is not None:
                label += f"\nV={values[state]:.3f}"
            ax.text(col + 0.5, y + 0.20, label, ha="center", va="center", fontsize=7.5, color="#334155")
    ax.set(xlim=(0, N), ylim=(0, N), aspect="equal", title=title)
    ax.axis("off")
    fig.tight_layout()
    fig.savefig(path, dpi=220, bbox_inches="tight")
    plt.close(fig)


def plot_value_pair(values: dict[str, np.ndarray], path: Path, title: str) -> None:
    fig, axes = plt.subplots(1, len(values), figsize=(6.2 * len(values), 5.4), constrained_layout=True)
    if len(values) == 1:
        axes = [axes]
    vmax = max(float(np.max(value)) for value in values.values())
    for ax, (name, value) in zip(axes, values.items(), strict=True):
        matrix = value.reshape(N, N)
        image = ax.imshow(matrix, cmap="viridis", vmin=0, vmax=max(vmax, 1e-9))
        for row in range(N):
            for col in range(N):
                ax.text(col, row, f"{matrix[row, col]:.3f}", ha="center", va="center", fontsize=7, color="white" if matrix[row, col] > vmax * 0.45 else "black")
        ax.set_title(name)
        ax.set_xticks(range(N))
        ax.set_yticks(range(N))
        fig.colorbar(image, ax=ax, shrink=0.78)
    fig.suptitle(title, fontsize=14, weight="bold")
    fig.savefig(path, dpi=220, bbox_inches="tight")
    plt.close(fig)
