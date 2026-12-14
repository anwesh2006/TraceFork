from collections import defaultdict

import networkx as nx

from .tracing import Run


def build_dependencies(run: Run) -> nx.DiGraph:
    graph = nx.DiGraph()
    last_writer = {}

    for event in run.events:
        if event.id in graph:
            raise ValueError(f"Duplicate event ID: {event.id}")
        graph.add_node(event.id, node=event.node)
        dependencies = defaultdict(list)
        for field in event.reads:
            if field in last_writer:
                dependencies[last_writer[field]].append(field)
        for source, fields in dependencies.items():
            graph.add_edge(source, event.id, fields=fields)
        for field in event.writes:
            last_writer[field] = event.id

    return graph


def backward_slice(graph: nx.DiGraph, failed_step: str) -> list[str]:
    upstream = nx.ancestors(graph, failed_step)
    return [step for step in nx.topological_sort(graph) if step in upstream]
