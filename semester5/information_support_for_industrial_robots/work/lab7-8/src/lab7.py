"""Computer practical 7: analysis of two policies in slippery FrozenLake."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from frozenlake_core import (
    GOAL_STATE,
    HOLE_STATES,
    MAP_LAYOUT,
    MAX_STEPS,
    N,
    SEED,
    START_STATE,
    deterministic_policy,
    exact_policy_value,
    make_env,
    plot_map,
    plot_policy,
    plot_value_pair,
    policy_transition_reward,
    simulate_policy,
    state_distributions,
    theoretical_outcomes,
    transition_arrays,
    uniform_policy,
)


GAMMA = 0.95
EPISODES = 20_000
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "lab7"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    env = make_env()
    p_actions, r_actions = transition_arrays(env)
    policies = {
        "Рівноймовірна π₁": uniform_policy(),
        "Детермінована π₂": deterministic_policy(),
    }

    plot_map(OUT / "map_numbered.png")
    plot_policy(policies["Детермінована π₂"], OUT / "policy_deterministic.png", "Власна детермінована політика π₂")

    results: dict[str, object] = {
        "configuration": {
            "map": list(MAP_LAYOUT),
            "size": N,
            "holes": list(HOLE_STATES),
            "start": START_STATE,
            "goal": GOAL_STATE,
            "is_slippery": True,
            "horizon": MAX_STEPS,
            "gamma": GAMMA,
            "episodes": EPISODES,
            "seed": SEED,
        },
        "policies": {},
    }
    values_for_plot: dict[str, np.ndarray] = {}
    distribution_for_plot: dict[str, np.ndarray] = {}

    for index, (name, policy) in enumerate(policies.items()):
        transition, _ = policy_transition_reward(policy, p_actions, r_actions)
        values, _ = exact_policy_value(policy, p_actions, r_actions, GAMMA)
        theory = theoretical_outcomes(transition, MAX_STEPS)
        simulation, _returns, _lengths = simulate_policy(
            policy, EPISODES, GAMMA, seed=SEED + index * 10_000
        )
        distributions = state_distributions(transition, [1, 5, 10, 25, 50, MAX_STEPS])
        results["policies"][name] = {
            "theory": theory,
            "simulation": simulation,
            "initial_value": float(values[START_STATE]),
            "state_distributions": {str(step): dist.tolist() for step, dist in distributions.items()},
        }
        values_for_plot[name] = values
        distribution_for_plot[name] = distributions[MAX_STEPS]

    plot_value_pair(values_for_plot, OUT / "value_functions.png", f"Функції цінності, γ={GAMMA}")

    labels = list(policies)
    x = np.arange(len(labels))
    width = 0.20
    fig, ax = plt.subplots(figsize=(9, 5.2))
    for offset, metric, caption, colour in (
        (-1.5, "success", "Успіх", "#16a34a"),
        (-0.5, "hole", "Ополонка", "#dc2626"),
        (0.5, "truncated", "Ліміт", "#f59e0b"),
    ):
        theory_values = [results["policies"][name]["theory"][metric] for name in labels]
        simulation_values = [results["policies"][name]["simulation"][metric] for name in labels]
        ax.bar(x + offset * width, theory_values, width, label=f"{caption}, розрахунок", color=colour, alpha=0.65)
        ax.bar(x + (offset + 1) * width, simulation_values, width, label=f"{caption}, моделювання", color=colour, alpha=1.0, hatch="//")
    ax.set_xticks(x, labels)
    ax.set_ylabel("Частка епізодів")
    ax.set_ylim(0, 1)
    ax.set_title("Розраховані та змодельовані результати")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(ncol=2, fontsize=8)
    fig.tight_layout()
    fig.savefig(OUT / "outcomes_comparison.png", dpi=220)
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(11.8, 5.0), constrained_layout=True)
    vmax = max(float(dist.max()) for dist in distribution_for_plot.values())
    for ax, (name, distribution) in zip(axes, distribution_for_plot.items(), strict=True):
        matrix = distribution.reshape(N, N)
        image = ax.imshow(matrix, cmap="magma", vmin=0, vmax=vmax)
        for row in range(N):
            for col in range(N):
                ax.text(col, row, f"{matrix[row, col]:.2f}", ha="center", va="center", fontsize=7, color="white" if matrix[row, col] > vmax * 0.35 else "black")
        ax.set_title(name)
        ax.set_xticks(range(N))
        ax.set_yticks(range(N))
        fig.colorbar(image, ax=ax, shrink=0.8)
    fig.suptitle(f"Розподіл станів після {MAX_STEPS} кроків")
    fig.savefig(OUT / "state_distributions.png", dpi=220, bbox_inches="tight")
    plt.close(fig)

    (OUT / "metrics.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "LAB 7 RESULTS",
        f"map={N}x{N}, holes={HOLE_STATES}, H={MAX_STEPS}, gamma={GAMMA}, episodes={EPISODES}",
    ]
    for name in labels:
        item = results["policies"][name]
        lines.extend(
            [
                f"\n{name}",
                f"  v_pi(s0) = {item['initial_value']:.6f}",
                "  theory: " + ", ".join(f"{key}={value:.6f}" for key, value in item["theory"].items()),
                "  simulation: " + ", ".join(f"{key}={value:.6f}" for key, value in item["simulation"].items()),
            ]
        )
    (OUT / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    env.close()
    print("\n".join(lines))


if __name__ == "__main__":
    main()

