from typing import Iterable, Sequence

import os.path
import networkx as nx
from sxpat.utils.graph import is_selection_convex
from sxpat.graph import IOGraph

from sxpat.specifications import Specifications

from sxpat.utils.log import log


def extract(circuit: IOGraph, specs: Specifications) -> Sequence[str]:
    graph = circuit._inner
    before_path = os.path.join(specs.path.run.graphviz, 'manual_subgraph_extraction.gv')
    after_path = os.path.join(specs.path.run.graphviz, 'manual_subgraph_extraction_confirmation.gv')

    # show graph
    export(graph, before_path)
    log.result(f'please open file "{before_path}" to view the graph.')

    while True:
        # parse selected nodes
        log.pause()
        selected_nodes = input('what nodes should be in the subgraph? write the names separated by spaces\n').split()
        log.resume()

        # check nodes existance
        if not all(n in graph.nodes for n in selected_nodes):
            log.warning('some of the selected nodes are not present in the graph')
            continue

        # check convexity
        if not is_selection_convex(graph, selected_nodes):
            log.warning('the selected nodes do not form a convex subgraph')
            continue

        # show resulting subgraph
        export(graph, after_path, selected_nodes)
        log.result(f'please open file "{after_path}" to view the selection.')

        # ask for confirmation
        while True:
            log.pause()
            choice = input(f'is the selection correct? [y/n] ').upper()
            log.resume()
            if choice in 'YN': break
        if choice == 'N': continue

        return selected_nodes


def export(graph: nx.DiGraph, path: str, colored: Iterable[str] = ()):
    colored = frozenset(colored)
    with open(path, 'w') as f:
        f.write('digraph manual_extraction {\n')
        for n in graph.nodes:
            if n in colored:
                f.write(f'"{n}" [label="{n}", fillcolor=red, style=filled];\n')
            else:
                f.write(f'"{n}" [label="{n}"];\n')
        for u, v in graph.edges: f.write(f'"{u}" -> "{v}";\n')
        f.write('}')
