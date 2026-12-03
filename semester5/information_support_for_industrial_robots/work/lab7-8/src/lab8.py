"""Computer practical 8: DP and first-visit Monte-Carlo control."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from frozenlake_core import (
    ACTION_SYMBOLS,
    MAP_LAYOUT,
    MAX_STEPS,
    N,
    N_ACTIONS,
    N_STATES,
    SEED,
    START_STATE,
    TERMINAL_STATES,
    actions_to_policy,
    exact_policy_value,
    make_env,
    plot_policy,
    policy_transition_reward,
    random_argmax,
    simulate_policy,
    theoretical_outcomes,
    transition_arrays,
    uniform_policy,
)

GAMMAS = (0.80, 0.99)
MC_GAMMA = 0.99
THETA = 1e-11
MC_PREDICTION_EPISODES = 30_000
MC_CONTROL_EPISODES = 60_000
MC_EPSILON = 0.20
TEST_EPISODES = 10_000
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "lab8"


def q_from_value(values: np.ndarray, p_actions: np.ndarray, r_actions: np.ndarray, gamma: float) -> np.ndarray:
    return r_actions.T + gamma * np.einsum("asj,j->sa", p_actions, values)


def evaluate_policy_iteratively(policy, p_actions, r_actions, gamma, theta=THETA):
    values = np.zeros(N_STATES)
    transition, reward = policy_transition_reward(policy, p_actions, r_actions)
    for iteration in range(1, 100_001):
        updated = reward + gamma * transition @ values
        if np.max(np.abs(updated - values)) < theta:
            return updated, iteration
        values = updated
    raise RuntimeError("Policy evaluation did not converge")


def policy_iteration(p_actions, r_actions, gamma):
    policy = uniform_policy()
    previous_actions = np.argmax(policy, axis=1)
    history = []
    for cycle in range(1, 1_001):
        values, evaluation_iterations = evaluate_policy_iteratively(policy, p_actions, r_actions, gamma)
        q_values = q_from_value(values, p_actions, r_actions, gamma)
        actions = np.argmax(q_values, axis=1)
        actions[list(TERMINAL_STATES)] = 0
        changed = np.flatnonzero(actions != previous_actions)
        history.append({"cycle": cycle, "evaluation_iterations": evaluation_iterations, "changed_states": changed.tolist()})
        new_policy = actions_to_policy(actions)
        if np.array_equal(actions, previous_actions):
            return new_policy, values, q_values, cycle, history
        policy = new_policy
        previous_actions = actions
    raise RuntimeError("Policy iteration did not stabilize")


def value_iteration(p_actions, r_actions, gamma):
    values = np.zeros(N_STATES)
    residuals = []
    for iteration in range(1, 100_001):
        q_values = q_from_value(values, p_actions, r_actions, gamma)
        updated = np.max(q_values, axis=1)
        updated[list(TERMINAL_STATES)] = 0.0
        residual = float(np.max(np.abs(updated - values)))
        residuals.append(residual)
        values = updated
        if residual < THETA:
            q_values = q_from_value(values, p_actions, r_actions, gamma)
            actions = np.argmax(q_values, axis=1)
            actions[list(TERMINAL_STATES)] = 0
            return actions_to_policy(actions), values, q_values, iteration, residuals
    raise RuntimeError("Value iteration did not converge")


def generate_episode(model, action_selector, rng):
    """Sample an episode directly from Gymnasium's transition model P."""
    state = START_STATE
    trajectory = []
    success = False
    for step in range(MAX_STEPS):
        action = int(action_selector(state, rng))
        transitions = model[state][action]
        sample = rng.random()
        cumulative = 0.0
        selected = transitions[-1]
        for candidate in transitions:
            cumulative += candidate[0]
            if sample <= cumulative:
                selected = candidate
                break
        _probability, next_state, reward, terminated = selected
        truncated = step + 1 >= MAX_STEPS and not terminated
        trajectory.append((state, action, float(reward), next_state))
        state = next_state
        if terminated or truncated:
            success = bool(terminated and reward > 0)
            break
    return trajectory, success


def discounted_returns(trajectory, gamma):
    returns = [0.0] * len(trajectory)
    value = 0.0
    for index in range(len(trajectory) - 1, -1, -1):
        value = trajectory[index][2] + gamma * value
        returns[index] = value
    return returns


def first_visit_mc_prediction(policy, exact_q, episodes, gamma):
    env = make_env()
    model = env.unwrapped.P
    rng = np.random.default_rng(SEED + 20_000)
    q_values = np.zeros((N_STATES, N_ACTIONS))
    counts = np.zeros((N_STATES, N_ACTIONS), dtype=int)
    checkpoints = {100, 500, 1_000, 5_000, 10_000, 20_000, episodes}
    errors = []
    for episode in range(1, episodes + 1):
        trajectory, _ = generate_episode(
            model,
            lambda _state, local_rng: local_rng.integers(N_ACTIONS),
            rng,
        )
        returns = discounted_returns(trajectory, gamma)
        seen = set()
        for index, (state, action, _reward, _next_state) in enumerate(trajectory):
            pair = (state, action)
            if pair in seen:
                continue
            seen.add(pair)
            counts[pair] += 1
            q_values[pair] += (returns[index] - q_values[pair]) / counts[pair]
        if episode in checkpoints:
            mask = counts > 0
            errors.append((episode, float(np.sqrt(np.mean((q_values[mask] - exact_q[mask]) ** 2)))))
    env.close()
    return q_values, counts, errors


def first_visit_mc_control(episodes, gamma, epsilon):
    env = make_env()
    model = env.unwrapped.P
    rng = np.random.default_rng(SEED + 40_000)
    q_values = np.zeros((N_STATES, N_ACTIONS))
    counts = np.zeros((N_STATES, N_ACTIONS), dtype=int)
    history = []
    batch_success = 0
    batch_returns = []
    batch_size = 1_000

    def epsilon_greedy(state, local_rng):
        if local_rng.random() < epsilon:
            return int(local_rng.integers(N_ACTIONS))
        return random_argmax(q_values[state], local_rng)

    for episode in range(1, episodes + 1):
        trajectory, success = generate_episode(model, epsilon_greedy, rng)
        returns = discounted_returns(trajectory, gamma)
        batch_success += int(success)
        batch_returns.append(returns[0] if returns else 0.0)
        seen = set()
        for index, (state, action, _reward, _next_state) in enumerate(trajectory):
            pair = (state, action)
            if pair in seen:
                continue
            seen.add(pair)
            counts[pair] += 1
            q_values[pair] += (returns[index] - q_values[pair]) / counts[pair]
        if episode % batch_size == 0:
            history.append({"episode": episode, "success_rate": batch_success / batch_size, "mean_return": float(np.mean(batch_returns))})
            batch_success = 0
            batch_returns.clear()

    actions = np.array([random_argmax(q_values[state], rng) for state in range(N_STATES)])
    actions[list(TERMINAL_STATES)] = 0
    env.close()
    return actions_to_policy(actions), q_values, counts, history


def find_successful_trajectory(policy):
    env = make_env()
    model = env.unwrapped.P
    rng = np.random.default_rng(SEED + 80_000)
    for attempt in range(1, 20_001):
        trajectory, success = generate_episode(
            model,
            lambda state, _local_rng: np.argmax(policy[state]),
            rng,
        )
        if success:
            env.close()
            return trajectory, discounted_returns(trajectory, MC_GAMMA)
    env.close()
    raise RuntimeError("No successful trajectory found")


def plot_trajectory(trajectory, path):
    fig, ax = plt.subplots(figsize=(6.6, 6.2))
    for row, line in enumerate(MAP_LAYOUT):
        for col, symbol in enumerate(line):
            state = row * N + col
            colour = {"S": "#b7e4c7", "G": "#ffe066", "H": "#ffb3b3"}.get(symbol, "#dbeafe")
            y = N - 1 - row
            ax.add_patch(plt.Rectangle((col, y), 1, 1, facecolor=colour, edgecolor="#334155"))
            ax.text(col + 0.5, y + 0.50, f"{symbol}\n{state}", ha="center", va="center", fontsize=8)
    states = [trajectory[0][0], *[step[3] for step in trajectory]]
    xs = [state % N + 0.5 for state in states]
    ys = [N - 1 - state // N + 0.5 for state in states]
    ax.plot(xs, ys, "o-", color="#7c3aed", linewidth=1.5, markersize=3.5, alpha=0.8)
    ax.scatter(xs[0], ys[0], s=70, color="#15803d", zorder=5, label="старт")
    ax.scatter(xs[-1], ys[-1], s=70, color="#ca8a04", zorder=5, label="ціль")
    ax.set(xlim=(0, N), ylim=(0, N), aspect="equal", title=f"Успішна траєкторія MC-політики, {len(trajectory)} кроків")
    ax.axis("off")
    ax.legend(loc="upper left")
    fig.tight_layout()
    fig.savefig(path, dpi=220, bbox_inches="tight")
    plt.close(fig)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    env = make_env()
    p_actions, r_actions = transition_arrays(env)
    results = {
        "configuration": {
            "map": list(MAP_LAYOUT), "horizon": MAX_STEPS, "gammas": list(GAMMAS),
            "theta": THETA, "mc_gamma": MC_GAMMA, "mc_epsilon": MC_EPSILON,
            "mc_prediction_episodes": MC_PREDICTION_EPISODES,
            "mc_control_episodes": MC_CONTROL_EPISODES, "test_episodes": TEST_EPISODES, "seed": SEED,
        },
        "dynamic_programming": {},
    }
    optimal_policies = {}
    convergence_rows = []
    for gamma in GAMMAS:
        pi_policy, pi_values, pi_q, pi_cycles, pi_history = policy_iteration(p_actions, r_actions, gamma)
        vi_policy, vi_values, vi_q, vi_iterations, vi_residuals = value_iteration(p_actions, r_actions, gamma)
        transition, _ = policy_transition_reward(vi_policy, p_actions, r_actions)
        outcomes = theoretical_outcomes(transition, MAX_STEPS)
        simulation, _returns, _lengths = simulate_policy(vi_policy, TEST_EPISODES, gamma, seed=SEED + int(gamma * 1000))
        results["dynamic_programming"][str(gamma)] = {
            "policy_iteration_cycles": pi_cycles,
            "policy_iteration_history": pi_history,
            "value_iteration_iterations": vi_iterations,
            "policy_equal": bool(np.array_equal(np.argmax(pi_policy, axis=1), np.argmax(vi_policy, axis=1))),
            "max_value_difference": float(np.max(np.abs(pi_values - vi_values))),
            "max_q_difference": float(np.max(np.abs(pi_q - vi_q))),
            "initial_value": float(vi_values[START_STATE]),
            "theoretical_outcomes": outcomes,
            "simulation": simulation,
            "actions": np.argmax(vi_policy, axis=1).tolist(),
            "values": vi_values.tolist(),
            "final_vi_residual": vi_residuals[-1],
        }
        optimal_policies[gamma] = vi_policy
        convergence_rows.extend([("Policy Iteration", gamma, pi_cycles), ("Value Iteration", gamma, vi_iterations)])
        plot_policy(vi_policy, OUT / f"dp_policy_gamma_{str(gamma).replace('.', '')}.png", f"Оптимальна політика, γ={gamma}", vi_values)

    fig, ax = plt.subplots(figsize=(8.5, 5.0))
    labels = [f"{method}\nγ={gamma}" for method, gamma, _count in convergence_rows]
    counts = [count for _method, _gamma, count in convergence_rows]
    bars = ax.bar(labels, counts, color=["#2563eb", "#7c3aed", "#2563eb", "#7c3aed"])
    ax.bar_label(bars)
    ax.set_ylabel("Кількість зовнішніх циклів / ітерацій")
    ax.set_title("Збіжність методів динамічного програмування")
    ax.grid(axis="y", alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT / "dp_convergence.png", dpi=220)
    plt.close(fig)

    uniform = uniform_policy()
    exact_uniform_values, exact_uniform_q = exact_policy_value(uniform, p_actions, r_actions, MC_GAMMA)
    mc_prediction_q, mc_prediction_counts, prediction_errors = first_visit_mc_prediction(uniform, exact_uniform_q, MC_PREDICTION_EPISODES, MC_GAMMA)
    mc_prediction_v = np.sum(uniform * mc_prediction_q, axis=1)
    prediction_rmse_v = float(np.sqrt(np.mean((mc_prediction_v - exact_uniform_values) ** 2)))
    fig, ax = plt.subplots(figsize=(8.2, 4.8))
    ax.plot([item[0] for item in prediction_errors], [item[1] for item in prediction_errors], "o-", color="#2563eb")
    ax.set_xscale("log")
    ax.set_xlabel("Кількість епізодів")
    ax.set_ylabel("RMSE для відвіданих Q(s,a)")
    ax.set_title("Збіжність First-Visit MC Prediction")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(OUT / "mc_prediction_error.png", dpi=220)
    plt.close(fig)

    mc_policy, mc_q, mc_counts, mc_history = first_visit_mc_control(MC_CONTROL_EPISODES, MC_GAMMA, MC_EPSILON)
    mc_metrics, _returns, _lengths = simulate_policy(mc_policy, TEST_EPISODES, MC_GAMMA, seed=SEED + 90_000)
    dp_policy = optimal_policies[MC_GAMMA]
    dp_metrics, _returns, _lengths = simulate_policy(dp_policy, TEST_EPISODES, MC_GAMMA, seed=SEED + 100_000)
    nonterminal = [state for state in range(N_STATES) if state not in TERMINAL_STATES]
    policy_agreement = float(np.mean(np.argmax(mc_policy, axis=1)[nonterminal] == np.argmax(dp_policy, axis=1)[nonterminal]))
    plot_policy(mc_policy, OUT / "mc_greedy_policy.png", "Жадна політика після MC Control", np.max(mc_q, axis=1))

    fig, axes = plt.subplots(2, 1, figsize=(9, 7.0), sharex=True, constrained_layout=True)
    episodes_axis = [int(item["episode"]) for item in mc_history]
    axes[0].plot(episodes_axis, [item["success_rate"] for item in mc_history], color="#16a34a")
    axes[0].set_ylabel("Успішність за 1000 епізодів")
    axes[0].grid(alpha=0.25)
    axes[1].plot(episodes_axis, [item["mean_return"] for item in mc_history], color="#7c3aed")
    axes[1].set_ylabel("Середній G₀")
    axes[1].set_xlabel("Навчальні епізоди")
    axes[1].grid(alpha=0.25)
    fig.suptitle("Навчання First-Visit MC Control, ε=0.20")
    fig.savefig(OUT / "mc_training.png", dpi=220, bbox_inches="tight")
    plt.close(fig)

    metrics = ("success", "hole", "truncated", "mean_discounted_return")
    captions = ("Успіх", "Ополонка", "Ліміт", "Середній G₀")
    x = np.arange(len(metrics))
    fig, ax = plt.subplots(figsize=(8.7, 5.0))
    ax.bar(x - 0.18, [dp_metrics[key] for key in metrics], 0.36, label="Value Iteration", color="#2563eb")
    ax.bar(x + 0.18, [mc_metrics[key] for key in metrics], 0.36, label="MC Control", color="#f97316")
    ax.set_xticks(x, captions)
    ax.set_ylim(0, 1)
    ax.set_title("Перевірка жадних політик на окремих епізодах")
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(OUT / "dp_mc_comparison.png", dpi=220)
    plt.close(fig)

    trajectory, trajectory_returns = find_successful_trajectory(mc_policy)
    plot_trajectory(trajectory, OUT / "successful_trajectory.png")
    first_visits = []
    seen = set()
    for index, ((state, action, reward, next_state), return_value) in enumerate(zip(trajectory, trajectory_returns, strict=True)):
        pair = (state, action)
        first = pair not in seen
        seen.add(pair)
        first_visits.append({
            "t": index, "state": state, "action": int(action), "action_symbol": str(ACTION_SYMBOLS[action]),
            "reward": reward, "next_state": next_state, "return": return_value, "first_visit": first,
        })

    results["mc_prediction"] = {
        "episodes": MC_PREDICTION_EPISODES,
        "visited_pairs": int(np.count_nonzero(mc_prediction_counts)),
        "rmse_v_all_states": prediction_rmse_v,
        "checkpoints": [{"episode": episode, "rmse_q_visited": error} for episode, error in prediction_errors],
    }
    results["mc_control"] = {
        "episodes": MC_CONTROL_EPISODES, "epsilon": MC_EPSILON,
        "visited_pairs": int(np.count_nonzero(mc_counts)),
        "policy_agreement_with_dp": policy_agreement,
        "mc_test": mc_metrics, "dp_test": dp_metrics,
        "actions": np.argmax(mc_policy, axis=1).tolist(), "history": mc_history,
        "successful_trajectory": first_visits,
    }
    (OUT / "metrics.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["LAB 8 RESULTS", f"map={N}x{N}, H={MAX_STEPS}, gammas={GAMMAS}, theta={THETA}"]
    for gamma in GAMMAS:
        item = results["dynamic_programming"][str(gamma)]
        lines.extend([
            f"\ngamma={gamma}", f"  PI cycles={item['policy_iteration_cycles']}",
            f"  VI iterations={item['value_iteration_iterations']}", f"  policies_equal={item['policy_equal']}",
            f"  max |V_PI-V_VI|={item['max_value_difference']:.3e}", f"  V*(s0)={item['initial_value']:.6f}",
            f"  success(theory)={item['theoretical_outcomes']['success']:.6f}",
        ])
    lines.extend([
        "\nMonte-Carlo", f"  prediction episodes={MC_PREDICTION_EPISODES}, V RMSE={prediction_rmse_v:.6f}",
        f"  control episodes={MC_CONTROL_EPISODES}, epsilon={MC_EPSILON}",
        f"  MC success={mc_metrics['success']:.6f}, DP success={dp_metrics['success']:.6f}",
        f"  policy agreement={policy_agreement:.6f}", f"  successful trajectory length={len(trajectory)}",
    ])
    (OUT / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    env.close()
    print("\n".join(lines))


if __name__ == "__main__":
    main()
