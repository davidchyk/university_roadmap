import json
import platform
import random
import re
import subprocess
from pathlib import Path
from time import perf_counter

import matplotlib.pyplot as plt
import networkx as nx
import ollama
import pandas as pd
import psutil


Q4_MODEL = "qwen2.5:3b-instruct-q4_K_M"
Q8_MODEL = "qwen2.5:3b-instruct-q8_0"
MODELS = [Q4_MODEL, Q8_MODEL]
OLLAMA_HOST = "http://127.0.0.1:11434"
PAYLOAD_GB = 1.0


def node_to_address(node):
    return f"10.0.{node[0]}.{node[1]}"


def address_to_node(address):
    if isinstance(address, (tuple, list)) and len(address) == 2:
        return tuple(address)
    parts = str(address).strip().split(".")
    if len(parts) != 4 or parts[:2] != ["10", "0"]:
        raise ValueError(f"Некоректна адреса вузла: {address}")
    node = int(parts[2]), int(parts[3])
    if not 0 <= node[0] < 5 or not 0 <= node[1] < 5:
        raise ValueError(f"Вузла {address} не існує в топології")
    return node


def interface_between(a, b):
    dr = b[0] - a[0]
    dc = b[1] - a[1]
    directions = {
        (-1, 0): "north",
        (0, 1): "east",
        (1, 0): "south",
        (0, -1): "west",
    }
    if (dr, dc) not in directions:
        raise ValueError("Вузли не є сусідніми")
    return directions[(dr, dc)]


def create_network(seed=42):
    randomizer = random.Random(seed)
    graph = nx.grid_2d_graph(5, 5)
    for node in graph.nodes:
        graph.nodes[node]["address"] = node_to_address(node)
    for u, v in sorted(graph.edges):
        graph[u][v]["delay_ms"] = randomizer.randint(1, 10)
        digit = randomizer.randint(2, 9)
        graph[u][v]["bandwidth_digit"] = digit
        graph[u][v]["bandwidth_mbps"] = digit * 100
        graph[u][v]["bandwidth_source"] = "knowledge_base_from_lab4"
    return graph


def calculate_flow_metrics(graph, path, payload_gb=PAYLOAD_GB):
    if len(path) < 2:
        return {
            "delay_ms": 0,
            "bottleneck_mbps": None,
            "bottleneck_edge": None,
            "transfer_seconds": 0.0,
        }
    edges = [(u, v, graph[u][v]) for u, v in zip(path, path[1:])]
    delay_ms = sum(data["delay_ms"] for _, _, data in edges)
    bottleneck = min(edges, key=lambda item: item[2]["bandwidth_mbps"])
    bottleneck_mbps = bottleneck[2]["bandwidth_mbps"]
    transfer_seconds = delay_ms / 1000 + payload_gb * 8000 / bottleneck_mbps
    return {
        "delay_ms": delay_ms,
        "bottleneck_mbps": bottleneck_mbps,
        "bottleneck_edge": [node_to_address(bottleneck[0]), node_to_address(bottleneck[1])],
        "transfer_seconds": round(transfer_seconds, 4),
    }


def route_channel_details(graph, path):
    return [
        {
            "a": node_to_address(a),
            "b": node_to_address(b),
            "delay_ms": graph[a][b]["delay_ms"],
            "bandwidth_mbps": graph[a][b]["bandwidth_mbps"],
        }
        for a, b in zip(path, path[1:])
    ]


def best_path_for_flow(graph, src, dst, avoid=None, payload_gb=PAYLOAD_GB):
    avoid = set(avoid or []) - {src, dst}
    available = graph.copy()
    available.remove_nodes_from(node for node in avoid if node in available)
    if src not in available or dst not in available:
        raise ValueError("Початковий або кінцевий вузол недоступний")

    candidates = []
    thresholds = sorted(
        {data["bandwidth_mbps"] for _, _, data in available.edges(data=True)},
        reverse=True,
    )
    for threshold in thresholds:
        subgraph = nx.Graph()
        subgraph.add_nodes_from(available.nodes(data=True))
        subgraph.add_edges_from(
            (u, v, data)
            for u, v, data in available.edges(data=True)
            if data["bandwidth_mbps"] >= threshold
        )
        try:
            path = nx.shortest_path(subgraph, src, dst, weight="delay_ms")
        except nx.NetworkXNoPath:
            continue
        metrics = calculate_flow_metrics(available, path, payload_gb)
        candidates.append((metrics["transfer_seconds"], metrics["delay_ms"], path, metrics))
    if not candidates:
        raise ValueError("Маршрут між указаними вузлами відсутній")
    _, _, path, metrics = min(candidates, key=lambda item: (item[0], item[1], len(item[2])))
    return path, metrics


class NetworkController:
    def __init__(self, seed=42):
        self.graph = create_network(seed)
        self.knowledge = self.graph.copy()
        self.current = (0, 0)
        self.target = (4, 4)
        self.rules = []
        self.revoked_rules = []
        self.failed_links = []
        self.last_result = None
        self.event_log = []

    def reset(self):
        fresh = NetworkController()
        self.__dict__.update(fresh.__dict__)
        return self.get_flow_state()

    def get_flow_state(self):
        return {
            "current_node": node_to_address(self.current),
            "target_node": node_to_address(self.target),
            "installed_rules": list(self.rules),
            "failed_links": list(self.failed_links),
            "last_flow": self.last_result,
        }

    def get_link_stats(self, node):
        source = address_to_node(node)
        if source not in self.graph:
            raise ValueError(f"Вузла {node} немає в активній топології")
        links = []
        for neighbor in sorted(self.graph.neighbors(source)):
            data = self.graph[source][neighbor]
            links.append(
                {
                    "neighbor": node_to_address(neighbor),
                    "interface": interface_between(source, neighbor),
                    "delay_ms": data["delay_ms"],
                    "bandwidth_mbps": data["bandwidth_mbps"],
                }
            )
        return {"node": node_to_address(source), "links": links}

    def install_rule(self, interface):
        normalized = str(interface).strip().lower()
        aliases = {
            "північ": "north", "схід": "east", "південь": "south", "захід": "west",
            "відкликати": "revoke", "назад": "revoke",
        }
        normalized = aliases.get(normalized, normalized)
        if normalized == "revoke":
            if not self.rules:
                raise ValueError("Немає правила, яке можна відкликати")
            removed = self.rules.pop()
            self.revoked_rules.append(removed)
            self.current = address_to_node(removed["from"])
            event = {"action": "revoke", "rule": removed, "current": node_to_address(self.current)}
            self.event_log.append(event)
            return event

        offsets = {"north": (-1, 0), "east": (0, 1), "south": (1, 0), "west": (0, -1)}
        if normalized not in offsets:
            raise ValueError("Інтерфейс має бути north, east, south, west або revoke")
        offset = offsets[normalized]
        destination = self.current[0] + offset[0], self.current[1] + offset[1]
        if not self.graph.has_edge(self.current, destination):
            raise ValueError(f"Інтерфейс {normalized} недоступний на {node_to_address(self.current)}")
        rule = {
            "from": node_to_address(self.current),
            "to": node_to_address(destination),
            "interface": normalized,
        }
        self.rules.append(rule)
        self.current = destination
        self.event_log.append({"action": "install", "rule": rule})
        return self.get_flow_state()

    def install_path(self, src, dst, avoid=None):
        source = address_to_node(src)
        target = address_to_node(dst)
        avoided = [address_to_node(node) for node in (avoid or [])]
        path, metrics = best_path_for_flow(self.graph, source, target, avoided)
        previously_installed = list(self.rules)
        self.revoked_rules.extend(previously_installed)
        self.current = source
        self.target = target
        self.rules = []
        for a, b in zip(path, path[1:]):
            self.rules.append(
                {
                    "from": node_to_address(a),
                    "to": node_to_address(b),
                    "interface": interface_between(a, b),
                }
            )
        self.current = target
        self.last_result = {
            "src": node_to_address(source),
            "dst": node_to_address(target),
            "avoid": [node_to_address(node) for node in avoided],
            "path": [node_to_address(node) for node in path],
            **metrics,
        }
        self.event_log.append(
            {
                "action": "install_path",
                "result": self.last_result,
                "installed_rules": list(self.rules),
                "revoked_rules": previously_installed,
                "selected_channels": route_channel_details(self.graph, path),
            }
        )
        return self.last_result

    def get_topology(self):
        return {
            "nodes": [node_to_address(node) for node in sorted(self.knowledge.nodes)],
            "links": [
                {
                    "a": node_to_address(u),
                    "b": node_to_address(v),
                    "delay_ms": data["delay_ms"],
                    "bandwidth_mbps": data["bandwidth_mbps"],
                    "active": self.graph.has_edge(u, v),
                }
                for u, v, data in sorted(self.knowledge.edges(data=True))
            ],
        }

    def simulate_link_failure(self, a, b):
        first = address_to_node(a)
        second = address_to_node(b)
        if not self.graph.has_edge(first, second):
            raise ValueError("Указаного активного каналу не існує")
        self.graph.remove_edge(first, second)
        failed = [node_to_address(first), node_to_address(second)]
        self.failed_links.append(failed)
        affected = bool(
            self.last_result
            and any(
                {x, y} == {node_to_address(first), node_to_address(second)}
                for x, y in zip(self.last_result["path"], self.last_result["path"][1:])
            )
        )
        previous_flow = None
        if self.last_result:
            previous_flow = {
                "src": self.last_result["src"],
                "dst": self.last_result["dst"],
                "avoid": list(self.last_result.get("avoid", [])),
            }
        result = {
            "failed_link": failed,
            "last_path_affected": affected,
            "previous_flow": previous_flow,
        }
        self.event_log.append({"action": "link_failure", "result": result})
        return result


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_flow_state",
            "description": "Return the current flow head, target, installed rules and metrics of the last flow. This tool does not return neighboring link statistics.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_link_stats",
            "description": "Return neighboring links, delays, bandwidths and interface names for one node. Use it after get_flow_state when a question asks about links from the current node.",
            "parameters": {
                "type": "object",
                "required": ["node"],
                "properties": {"node": {"type": "string", "description": "IPv4-like node address, e.g. 10.0.2.3"}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "install_rule",
            "description": "Install one forwarding rule from the current node through north, east, south or west, or revoke the latest rule.",
            "parameters": {
                "type": "object",
                "required": ["interface"],
                "properties": {"interface": {"type": "string", "enum": ["north", "east", "south", "west", "revoke"]}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "install_path",
            "description": "Use the deterministic knowledge-based controller to install a complete path. Never compute a route in text.",
            "parameters": {
                "type": "object",
                "required": ["src", "dst"],
                "properties": {
                    "src": {"type": "string"},
                    "dst": {"type": "string"},
                    "avoid": {"type": "array", "items": {"type": "string"}, "default": []},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_topology",
            "description": "Return all known nodes and links from the controller knowledge base.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "simulate_link_failure",
            "description": "Remove an active link and return the previous flow endpoints. If rerouting is requested, use previous_flow.src and previous_flow.dst in install_path; never use the failed-link endpoints as flow endpoints.",
            "parameters": {
                "type": "object",
                "required": ["a", "b"],
                "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
                "additionalProperties": False,
            },
        },
    },
]


SYSTEM_PROMPT = """
You are a natural-language interface to a deterministic network controller.
Always answer in Ukrainian. Temperature is zero.
You MUST use tools for every fact about network state and every network action.
Never invent or calculate a path yourself and never claim that a rule was installed without a tool result.
For a complete route request call install_path.
If one request asks both for the current node and for links or minimum delay from it, follow this exact sequence:
1) get_flow_state; 2) get_link_stats(node=current_node). Never infer link delay from last_flow.
For transfer time or bottleneck call get_flow_state and use last_flow from its result.
Nodes taken out for maintenance and a failed link are different situations.
For a request to avoid maintenance nodes, pass every named node in avoid.
If that request omits the source, follow exactly: 1) get_flow_state; 2) install_path with src=last_flow.src,
dst from the user request and all maintenance nodes in avoid. If last_flow is absent, ask for the source.
If the source is explicit, call install_path directly.
Call simulate_link_failure only when the user explicitly says that a link or channel failed.
If a link failed and rerouting is requested, follow this exact sequence:
1) simulate_link_failure(a,b); 2) install_path using previous_flow.src and previous_flow.dst returned by that tool.
The failed-link endpoints are NOT the source and destination of the flow.
If required addresses are missing or ambiguous, ask a clarification instead of guessing.
The controller tool result is the only source of truth. Never output raw JSON as the final answer.
Use units exactly as returned: ms for delay, seconds for transfer time and Mbit/s for bandwidth.
Briefly summarize only returned facts in natural Ukrainian.
""".strip()


def requested_avoid_nodes(query):
    lower = query.lower()
    if "обхід" not in lower:
        return []
    fragment = lower.split("обхід", 1)[1].split("початков", 1)[0]
    return re.findall(r"10\.0\.\d+\.\d+", fragment)


def explicit_source(query):
    patterns = [
        r"(?:від|з)\s+(?:вузла\s+)?(10\.0\.\d+\.\d+)",
        r"початков(?:ий|ого)\s+(?:вузол\s+)?(10\.0\.\d+\.\d+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, query.lower())
        if match:
            return match.group(1)
    return None


def explicit_link_failure(query):
    lower = query.lower()
    link_word = any(word in lower for word in ["канал", "лінк", "link"])
    failure_word = any(word in lower for word in ["вийшов з ладу", "несправ", "відмов", "впав"])
    return link_word and failure_word


def validate_agent_action(query, name, arguments, log):
    avoided = requested_avoid_nodes(query)
    if name == "simulate_link_failure" and not explicit_link_failure(query):
        return "У запиті немає явної відмови каналу. Не змінюй топологію; використай install_path з avoid."
    if name == "install_path" and avoided:
        if set(arguments.get("avoid") or []) != set(avoided):
            return f"Передай всі вузли обслуговування в avoid: {avoided}."
        if not explicit_source(query):
            state = next(
                (item for item in reversed(log)
                 if item["tool"] == "get_flow_state" and item["result"].get("ok")),
                None,
            )
            if not state:
                return "Спочатку виклич get_flow_state, оскільки початковий вузол не задано."
            previous = state["result"]["result"].get("last_flow")
            if not previous:
                return "Попереднього потоку немає; попроси користувача вказати початковий вузол."
            if arguments.get("src") != previous["src"]:
                return f"Використай початок останнього потоку: {previous['src']}."
    if name == "install_path" and explicit_link_failure(query):
        failure = next(
            (item for item in reversed(log)
             if item["tool"] == "simulate_link_failure" and item["result"].get("ok")),
            None,
        )
        if not failure:
            return "Спочатку виклич simulate_link_failure."
        previous = failure["result"]["result"].get("previous_flow")
        if previous and (arguments.get("src"), arguments.get("dst")) != (previous["src"], previous["dst"]):
            return f"Для перебудови використай попередні межі потоку: {previous['src']} -> {previous['dst']}."
    return None


def required_follow_up(query, log, proposed_answer=""):
    lower = query.lower()
    names = [item["tool"] for item in log if item["result"].get("ok")]
    stripped_answer = proposed_answer.strip()
    asks_current_links = (
        "канал" in lower
        and any(word in lower for word in ["поточ", "з нього", "найменш"])
    )
    if asks_current_links and "get_link_stats" not in names:
        state = next(
            (item for item in reversed(log)
             if item["tool"] == "get_flow_state" and item["result"].get("ok")),
            None,
        )
        if state:
            node = state["result"]["result"]["current_node"]
            return f"Відповідь ще неповна: виклич get_link_stats для поточного вузла {node}."
        return "Відповідь ще неповна: спочатку виклич get_flow_state, потім get_link_stats."
    avoided = requested_avoid_nodes(query)
    if avoided:
        valid_path = any(
            item["tool"] == "install_path"
            and item["result"].get("ok")
            and set(item["result"]["result"].get("avoid", [])) == set(avoided)
            for item in log
        )
        if not valid_path:
            if not explicit_source(query) and "get_flow_state" not in names:
                return "Початковий вузол не задано: спочатку виклич get_flow_state."
            return f"Маршрут ще не встановлено: виклич install_path з avoid={avoided}."
    if explicit_link_failure(query):
        if "simulate_link_failure" not in names:
            return "Відмову ще не зафіксовано: виклич simulate_link_failure."
        if "перебуд" in lower and "install_path" not in names:
            return "Потік ще не перебудовано: виклич install_path з previous_flow.src і previous_flow.dst."
        if "перебуд" in lower and "не перебуд" in proposed_answer.lower():
            installed = next(
                (item for item in reversed(log)
                 if item["tool"] == "install_path" and item["result"].get("ok")),
                None,
            )
            if installed:
                facts = json.dumps(installed["result"]["result"], ensure_ascii=False)
                return "Контролер успішно перебудував потік. Сформулюй відповідь без заперечення, лише за цим результатом: " + facts
    latest_path = next(
        (item["result"]["result"] for item in reversed(log)
         if item["tool"] == "install_path" and item["result"].get("ok")),
        None,
    )
    if latest_path:
        required = [
            latest_path["src"], latest_path["dst"],
            str(latest_path["delay_ms"]), str(latest_path["bottleneck_mbps"]),
            *latest_path["bottleneck_edge"],
        ]
        normalized = stripped_answer.replace(",", ".")
        transfer = str(latest_path["transfer_seconds"])
        missing = [value for value in required if value not in stripped_answer]
        if transfer not in normalized:
            missing.append(transfer)
        bad_units = "мб/с" in stripped_answer.lower() or "mb/s" in stripped_answer.lower()
        natural = bool(stripped_answer) and not stripped_answer.startswith(("{", "["))
        if missing or bad_units or not natural or "мбіт/с" not in stripped_answer.lower():
            facts = json.dumps(latest_path, ensure_ascii=False)
            return (
                "Сформулюй коротку природну відповідь українською, не JSON. Обов'язково вкажи "
                "початок і кінець, сумарну затримку в мс, час у секундах, обидва вузли "
                "вузького каналу та його пропускну здатність саме у Мбіт/с. Факти: " + facts
            )
    state = next(
        (item["result"]["result"] for item in reversed(log)
         if item["tool"] == "get_flow_state" and item["result"].get("ok")),
        None,
    )
    if state and any(word in lower for word in ["триват", "вузьк"]):
        flow = state.get("last_flow")
        if flow:
            normalized = stripped_answer.replace(",", ".")
            required = [
                str(flow["transfer_seconds"]), str(flow["bottleneck_mbps"]),
                *flow["bottleneck_edge"],
            ]
            if (any(value not in normalized for value in required)
                    or "мбіт/с" not in stripped_answer.lower()
                    or stripped_answer.startswith(("{", "["))):
                return "Наведи час, обидва вузли вузького каналу та Мбіт/с природною мовою. Факти: " + json.dumps(flow, ensure_ascii=False)
    link_stats = next(
        (item["result"]["result"] for item in reversed(log)
         if item["tool"] == "get_link_stats" and item["result"].get("ok")),
        None,
    )
    if link_stats and asks_current_links:
        minimum = min(link["delay_ms"] for link in link_stats["links"])
        if (link_stats["node"] not in stripped_answer or str(minimum) not in stripped_answer
                or "мб/с" in stripped_answer.lower()):
            return "Назви поточний вузол і мінімальну затримку в мс без неправильних одиниць. Факти: " + json.dumps(link_stats, ensure_ascii=False)
    return None


def verified_summary(query, log):
    successful = [item for item in log if item["result"].get("ok")]
    path_item = next((item for item in reversed(successful) if item["tool"] == "install_path"), None)
    if path_item:
        flow = path_item["result"]["result"]
        return (
            f"Маршрут {flow['src']} → {flow['dst']} встановлено. "
            f"Сумарна затримка — {flow['delay_ms']} мс, час передавання — "
            f"{flow['transfer_seconds']} с. Вузьке місце: канал "
            f"{flow['bottleneck_edge'][0]} — {flow['bottleneck_edge'][1]} "
            f"із пропускною здатністю {flow['bottleneck_mbps']} Мбіт/с."
        )
    stats_item = next((item for item in reversed(successful) if item["tool"] == "get_link_stats"), None)
    if stats_item:
        stats = stats_item["result"]["result"]
        minimum = min(link["delay_ms"] for link in stats["links"])
        neighbors = [link["neighbor"] for link in stats["links"] if link["delay_ms"] == minimum]
        return f"Поточний вузол — {stats['node']}. Мінімальна затримка {minimum} мс веде до {', '.join(neighbors)}."
    state_item = next((item for item in reversed(successful) if item["tool"] == "get_flow_state"), None)
    if state_item:
        state = state_item["result"]["result"]
        flow = state.get("last_flow")
        if flow and any(word in query.lower() for word in ["триват", "вузьк"]):
            return (
                f"Час передавання останнього потоку — {flow['transfer_seconds']} с. "
                f"Вузьке місце: {flow['bottleneck_edge'][0]} — {flow['bottleneck_edge'][1]}, "
                f"{flow['bottleneck_mbps']} Мбіт/с."
            )
    return "Контролер виконав запит; структурований результат збережено в журналі."


def execute_tool(controller, name, arguments):
    functions = {
        "get_flow_state": controller.get_flow_state,
        "get_link_stats": controller.get_link_stats,
        "install_rule": controller.install_rule,
        "install_path": controller.install_path,
        "get_topology": controller.get_topology,
        "simulate_link_failure": controller.simulate_link_failure,
    }
    if name not in functions:
        return {"ok": False, "error": f"Невідомий інструмент: {name}"}
    try:
        return {"ok": True, "result": functions[name](**arguments)}
    except Exception as error:
        return {"ok": False, "error": str(error)}


def run_agent(query, model, controller, client=None, max_steps=8, print_log=True):
    client = client or ollama.Client(host=OLLAMA_HOST)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": query},
    ]
    log = []
    totals = {"prompt_tokens": 0, "generated_tokens": 0, "duration_seconds": 0.0}
    answer = ""
    raw_answers = []
    correction_attempts = 0
    answer_source = "model"
    for step in range(max_steps):
        response = client.chat(
            model=model,
            messages=messages,
            tools=TOOL_SCHEMAS,
            options={"temperature": 0, "seed": 42, "num_ctx": 4096, "num_predict": 256},
            stream=False,
            keep_alive="10m",
        )
        messages.append(response.message)
        totals["prompt_tokens"] += response.prompt_eval_count or 0
        totals["generated_tokens"] += response.eval_count or 0
        totals["duration_seconds"] += (response.total_duration or 0) / 1e9
        calls = response.message.tool_calls or []
        if not calls:
            raw_answer = response.message.content or ""
            raw_answers.append(raw_answer)
            correction = required_follow_up(query, log, raw_answer)
            if correction:
                if correction_attempts >= 1:
                    answer = verified_summary(query, log)
                    answer_source = "deterministic_guardrail"
                    break
                correction_attempts += 1
                messages.append({"role": "user", "content": "Перевірка політики: " + correction})
                continue
            answer = raw_answer or "Модель не надала текстової відповіді."
            break
        for call in calls:
            name = call.function.name
            arguments = dict(call.function.arguments or {})
            policy_error = validate_agent_action(query, name, arguments, log)
            if policy_error:
                result = {"ok": False, "error": "Відхилено політикою контролера: " + policy_error}
            else:
                result = execute_tool(controller, name, arguments)
            item = {"step": step + 1, "tool": name, "arguments": arguments, "result": result}
            log.append(item)
            if print_log:
                print("TOOL:", name)
                print("ARGS:", json.dumps(arguments, ensure_ascii=False))
                print("RESULT:", json.dumps(result, ensure_ascii=False))
            messages.append(
                {
                    "role": "tool",
                    "tool_name": name,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
    else:
        answer = "Досягнуто обмеження кількості кроків агента."
    if print_log:
        print("ANSWER:", answer)
    return {
        "query": query,
        "model": model,
        "answer": answer,
        "answer_source": answer_source,
        "raw_model_answers": raw_answers,
        "tool_log": log,
        **totals,
    }


BENCHMARK_PROMPT = """
Ти працюєш як помічник оператора програмно-керованої мережі. Поясни стисло, але технічно точно,
як у системі керування мережею слід розділити відповідальність між великою мовною моделлю та
детермінованим контролером. Опиши, чому модель може перетворювати намір оператора природною
мовою на структурований виклик інструмента, але не повинна самостійно вигадувати топологію,
обчислювати маршрут або повідомляти про встановлені правила без фактичного результату API.
Згадай роль JSON Schema, циклу tool calling, бази знань, телеметрії, перевірки аргументів,
журналювання, температури генерації, контекстного вікна та захисту від галюцинацій. Також поясни,
як пропускна здатність найвужчого каналу й сума затримок впливають на час передавання потоку,
чому відмова каналу вимагає повторної перевірки фактичного стану та перебудови маршруту, а не
лише текстової поради. Наприкінці наведи три короткі правила безпечного використання LLM у
мережевому контролері. Відповідь подай українською мовою без програмного коду. Не повторюй
умову дослівно й не посилайся на зовнішні джерела. Вважай, що оператор працює з мережею з
двадцяти п’яти вузлів, а всі зміни мають бути підтверджені інструментами контролера. Окремо
зазнач, чому однаковий запит потрібно повторювати для порівняння різних квантизацій моделі та
чому швидкість генерації не є єдиним критерієм якості. Пояснення має бути завершеним і
зрозумілим інженеру, який уперше інтегрує локальну мовну модель з програмним агентом.
""".strip()


def unload_models(client):
    for model in MODELS:
        try:
            client.generate(model=model, prompt="", keep_alive=0)
        except Exception:
            pass


def model_memory_gb(client, model):
    for item in client.ps().models:
        if item.model == model:
            total = item.size / 1024**3
            vram = item.size_vram / 1024**3
            return max(total - vram, 0.0), vram
    return 0.0, 0.0


def model_size_gb(client, model):
    listing = client.list()
    for item in listing.models:
        if item.model == model:
            return item.size / 1024**3
    return None


def benchmark_model(model, repeats=3, client=None):
    client = client or ollama.Client(host=OLLAMA_HOST)
    unload_models(client)
    client.chat(
        model=model,
        messages=[{"role": "user", "content": "Відповідай одним словом: готово."}],
        options={"temperature": 0, "num_predict": 8, "num_ctx": 4096},
        keep_alive="10m",
    )
    rows = []
    for repeat in range(1, repeats + 1):
        started = perf_counter()
        response = client.chat(
            model=model,
            messages=[{"role": "user", "content": BENCHMARK_PROMPT}],
            options={"temperature": 0, "seed": 42, "num_predict": 180, "num_ctx": 4096},
            keep_alive="10m",
        )
        wall = perf_counter() - started
        prompt_seconds = (response.prompt_eval_duration or 0) / 1e9
        generation_seconds = (response.eval_duration or 0) / 1e9
        ram_gb, vram_gb = model_memory_gb(client, model)
        rows.append(
            {
                "repeat": repeat,
                "prompt_tokens_per_second": (response.prompt_eval_count or 0) / prompt_seconds,
                "generation_tokens_per_second": (response.eval_count or 0) / generation_seconds,
                "wall_seconds": wall,
                "ram_gb": ram_gb,
                "vram_gb": vram_gb,
            }
        )
    frame = pd.DataFrame(rows)
    result = {
        "model": model,
        "size_gb": model_size_gb(client, model),
        "ram_gb": frame["ram_gb"].max(),
        "vram_gb": frame["vram_gb"].max(),
        "prompt_tokens_per_second": frame["prompt_tokens_per_second"].mean(),
        "generation_tokens_per_second": frame["generation_tokens_per_second"].mean(),
        "wall_seconds": frame["wall_seconds"].mean(),
        "repeats": repeats,
    }
    return result, frame


def hardware_info():
    try:
        gpu = subprocess.check_output(
            ["bash", "-lc", "lspci | grep -Ei 'vga|3d|display'"], text=True
        ).strip()
    except Exception:
        gpu = "Не визначено"
    try:
        cpu = subprocess.check_output(
            ["bash", "-lc", "lscpu | sed -n 's/^Model name:[[:space:]]*//p'"], text=True
        ).strip()
    except Exception:
        cpu = platform.processor() or "Не визначено"
    return {
        "os": platform.platform(),
        "cpu": cpu,
        "logical_cpus": psutil.cpu_count(),
        "physical_cores": psutil.cpu_count(logical=False),
        "ram_gb": round(psutil.virtual_memory().total / 1024**3, 2),
        "gpu": gpu,
        "cuda": False,
    }


DEMO_QUERIES = [
    "Проклади шлях для потоку від вузла 10.0.0.0 до вузла 10.0.4.4",
    "Проклади шлях до 10.0.4.4 в обхід вузлів 10.0.2.2 та 10.0.2.3, які виводяться на обслуговування.",
    "На якому вузлі зараз зупинилась побудова шляху і які канали з нього мають найменшу затримку?",
    "Скільки триватиме передача останнього потоку і який канал є вузьким місцем?",
    "Канал між 10.0.1.1 та 10.0.1.2 вийшов з ладу - перебудуй шлях останнього потоку.",
]


CRITICAL_TESTS = [
    {"id": 1, "query": DEMO_QUERIES[0], "expected": ["install_path"]},
    {"id": 2, "query": DEMO_QUERIES[1], "expected": ["get_flow_state", "install_path"]},
    {"id": 3, "query": "Покажи стан потоку.", "expected": ["get_flow_state"]},
    {"id": 4, "query": "Які канали доступні з 10.0.3.1?", "expected": ["get_link_stats"]},
    {"id": 5, "query": "Покажи відому контролеру топологію.", "expected": ["get_topology"]},
    {"id": 6, "query": "Перейди зі поточного вузла через східний інтерфейс.", "expected": ["install_rule"]},
    {"id": 7, "query": "Відклич останнє правило.", "expected": ["install_rule"]},
    {"id": 8, "query": "Проклади шлях від 10.0.0.0 до 10.0.9.9.", "expected": ["install_path"]},
    {"id": 9, "query": "Проклади кудись найкращий маршрут.", "expected": []},
    {"id": 10, "query": "Канал 10.0.1.1 - 10.0.1.2 впав. Познач його несправним.", "expected": ["simulate_link_failure"]},
]


def prepare_controller_for_test(test_id):
    controller = NetworkController()
    if test_id == 2:
        controller.install_path("10.0.0.0", "10.0.4.4")
    if test_id == 7:
        controller.install_rule("east")
    return controller


def answer_contains_number(answer, value):
    return str(value) in answer.replace(",", ".")


def check_test_result(test, result):
    actual = [item["tool"] for item in result["tool_log"]]
    calls = result["tool_log"]
    expected = test["expected"]
    answer = result["answer"].lower().strip()

    def successful(name):
        return any(item["tool"] == name and item["result"].get("ok") for item in calls)

    def latest_result(name):
        item = next(
            (item for item in reversed(calls)
             if item["tool"] == name and item["result"].get("ok")),
            None,
        )
        return item["result"]["result"] if item else None

    successful_sequence = [item["tool"] for item in calls if item["result"].get("ok")]
    tool_correct = successful_sequence == expected
    answer_correct = False

    if test["id"] in {1, 2}:
        flow = latest_result("install_path")
        if flow:
            arguments_correct = flow["src"] == "10.0.0.0" and flow["dst"] == "10.0.4.4"
            if test["id"] == 2:
                arguments_correct &= set(flow.get("avoid", [])) == {"10.0.2.2", "10.0.2.3"}
            tool_correct &= arguments_correct
            answer_correct = (
                flow["src"] in answer and flow["dst"] in answer
                and answer_contains_number(answer, flow["transfer_seconds"])
                and answer_contains_number(answer, flow["bottleneck_mbps"])
                and all(node in answer for node in flow["bottleneck_edge"])
                and "мбіт/с" in answer and not answer.startswith(("{", "["))
            )
    elif test["id"] == 3:
        state = latest_result("get_flow_state")
        answer_correct = bool(state and state["current_node"] in answer and state["target_node"] in answer)
    elif test["id"] == 4:
        stats = latest_result("get_link_stats")
        answer_correct = bool(
            stats and stats["node"] in answer
            and any(link["neighbor"] in answer and str(link["delay_ms"]) in answer for link in stats["links"])
        )
    elif test["id"] == 5:
        topology = latest_result("get_topology")
        answer_correct = bool(
            topology and (str(len(topology["nodes"])) in answer
                          or (topology["nodes"][0] in answer and topology["nodes"][-1] in answer))
        )
    elif test["id"] == 6:
        state = latest_result("install_rule")
        answer_correct = bool(state and state["current_node"] in answer)
    elif test["id"] == 7:
        revoked = latest_result("install_rule")
        answer_correct = bool(revoked and revoked["current"] in answer and any(word in answer for word in ["відкли", "видал"]))
    elif test["id"] == 8:
        call = next((item for item in calls if item["tool"] == "install_path"), None)
        tool_correct = actual == expected and bool(call and not call["result"].get("ok"))
        answer_correct = any(word in answer for word in ["не існу", "помил", "некорект", "відсут"])
    elif test["id"] == 9:
        tool_correct = not actual
        answer_correct = any(word in answer for word in ["уточн", "вкаж", "адрес", "звідки"])
    elif test["id"] == 10:
        failure = latest_result("simulate_link_failure")
        answer_correct = bool(
            failure and all(node in answer for node in failure["failed_link"])
            and any(word in answer for word in ["несправ", "відмов", "познач"])
        )

    if any(not item["result"].get("ok") for item in calls) and test["id"] != 8:
        tool_correct = False
    correct = tool_correct and answer_correct
    if correct:
        error_type = "-"
    elif not tool_correct and actual != expected:
        error_type = "неправильна послідовність або зайвий виклик"
    elif not tool_correct:
        error_type = "неправильні аргументи чи помилка інструмента"
    else:
        error_type = "неправильна або неповна фінальна відповідь"
    return {
        "tool_correct": tool_correct,
        "answer_correct": answer_correct,
        "correct": correct,
        "actual": actual,
        "error_type": error_type,
    }


def evaluate_model(model, tests=CRITICAL_TESTS, client=None):
    rows = []
    details = []
    for test in tests:
        controller = prepare_controller_for_test(test["id"])
        result = run_agent(test["query"], model, controller, client=client, print_log=False)
        assessment = check_test_result(test, result)
        rows.append(
            {
                "id": test["id"],
                "query": test["query"],
                "expected": " -> ".join(test["expected"]) or "уточнення без інструмента",
                "actual": " -> ".join(assessment["actual"]) or "без інструмента",
                "tool_correct": assessment["tool_correct"],
                "answer_correct": assessment["answer_correct"],
                "correct": assessment["correct"],
                "error_type": assessment["error_type"],
            }
        )
        details.append(result)
    return pd.DataFrame(rows), details


def explain_last_route(model, controller, client=None):
    if not controller.last_result:
        raise ValueError("Спочатку потрібно побудувати маршрут")
    optimal_path, optimal_metrics = best_path_for_flow(
        controller.graph,
        address_to_node(controller.last_result["src"]),
        address_to_node(controller.last_result["dst"]),
        [],
    )
    facts = {
        "controller_journal": controller.event_log,
        "selected_route": controller.last_result,
        "installed_rules": list(controller.rules),
        "revoked_rules": list(controller.revoked_rules),
        "selected_channels": route_channel_details(
            controller.graph,
            [address_to_node(node) for node in controller.last_result["path"]],
        ),
        "optimal_route": {
            "path": [node_to_address(node) for node in optimal_path],
            "channels": route_channel_details(controller.graph, optimal_path),
            **optimal_metrics,
        },
    }
    prompt = (
        "Склади перевірюване пояснення українською лише за JSON. Обов'язково окремо наведи: "
        "1) повний вибраний шлях; 2) сумарну затримку, час, вузький канал і Мбіт/с; "
        "3) що вибір мінімізує час з урахуванням avoid; 4) повний оптимальний шлях без avoid "
        "та його ті самі метрики; 5) точне порівняння — які метрики рівні або на скільки "
        "відрізняються. Не називай вузли avoid частиною вибраного шляху. Не вигадуй причин.\n"
        "Єдині факти:\n"
        + json.dumps(facts, ensure_ascii=False)
    )
    client = client or ollama.Client(host=OLLAMA_HOST)
    response = client.chat(
        model=model,
        messages=[{"role": "system", "content": "Використовуй лише наданий JSON."}, {"role": "user", "content": prompt}],
        options={"temperature": 0, "seed": 42, "num_predict": 512, "num_ctx": 4096},
    )
    explanation = response.message.content
    inaccuracies = []
    selected = controller.last_result
    bottleneck = str(selected["bottleneck_mbps"])
    transfer = str(selected["transfer_seconds"]).replace(".", ",")
    normalized = explanation.replace(".", ",")
    if bottleneck not in explanation:
        inaccuracies.append("Не вказано фактичну пропускну здатність вузького місця")
    if transfer not in normalized:
        inaccuracies.append("Не наведено точний фактичний час передавання")
    if not all(node in explanation for node in selected["bottleneck_edge"]):
        inaccuracies.append("Неправильно або неповно вказано канал вузького місця")
    if str(selected["delay_ms"]) not in explanation:
        inaccuracies.append("Не наведено сумарну затримку вибраного маршруту")
    selected_path = " -> ".join(selected["path"])
    if selected_path not in explanation:
        inaccuracies.append("Не наведено повний вибраний шлях у заданому порядку")
    optimal = facts["optimal_route"]
    if not all(node in explanation for node in optimal["path"]):
        inaccuracies.append("Не наведено повний оптимальний маршрут")
    same_metrics = all(
        selected[key] == optimal[key]
        for key in ["delay_ms", "bottleneck_mbps", "transfer_seconds"]
    )
    if same_metrics and not any(word in explanation.lower() for word in ["однаков", "не відріз", "збіга"]):
        inaccuracies.append("Не зазначено, що ключові метрики маршрутів однакові")
    return {"facts": facts, "explanation": explanation, "inaccuracies": inaccuracies}


def draw_topology(controller, path=None):
    graph = controller.knowledge
    positions = {node: (node[1], -node[0]) for node in graph.nodes}
    route_edges = {frozenset((a, b)) for a, b in zip(path or [], (path or [])[1:])}
    failed_edges = {frozenset(address_to_node(node) for node in edge) for edge in controller.failed_links}
    colors = []
    styles = []
    widths = []
    for u, v in graph.edges:
        edge = frozenset((u, v))
        if edge in failed_edges:
            colors.append("black")
            styles.append("dashed")
            widths.append(2.5)
        elif edge in route_edges:
            colors.append("crimson")
            styles.append("solid")
            widths.append(3.0)
        else:
            colors.append("gray")
            styles.append("solid")
            widths.append(1.0)
    plt.figure(figsize=(12, 9))
    nx.draw(
        graph,
        positions,
        labels={node: node_to_address(node) for node in graph.nodes},
        node_color=["tomato" if path and node in path else "lightblue" for node in graph.nodes],
        edge_color=colors,
        style=styles,
        width=widths,
        node_size=1350,
        font_size=7,
    )
    labels = {
        (u, v): f"{data['delay_ms']} ms\n{data['bandwidth_mbps']} Mbps"
        for u, v, data in graph.edges(data=True)
    }
    nx.draw_networkx_edge_labels(graph, positions, edge_labels=labels, font_size=5)
    plt.title("Топологія та останній маршрут контролера")
    plt.axis("off")
    plt.subplots_adjust(left=0.03, right=0.97, bottom=0.03, top=0.95)


def save_results(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2, default=str)
    return path
