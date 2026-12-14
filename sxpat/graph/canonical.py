"""Canonical hash of a circuit, and an exact O(N) equivalence check to confirm a hash hit.

Two circuits hash equal exactly when they are isomorphic as circuits: the hash comes from the
structure alone, so node names, insertion order and object identity never enter it.

The canonical order
-------------------
System inputs are ranked first, by index (bit significance is structural). Every other node is
ranked once all of its predecessors are: among the nodes that are ready, the one with the
lexicographically smallest key wins, where the key is `(node type, sorted predecessor ranks)`.

In a NAND/NOT-level netlist a gate is determined by its type and the multiset of its predecessors
-- an arity-2 AND and an arity-1 NOT cannot share a key, and two gates with the same predecessors
compute the same function and have been merged -- so keys are unique and the greedy order is a
total order. The emitted sequence therefore reconstructs the circuit: `canonical_signature` is a
complete invariant, and the hash of it is a canonical fingerprint rather than a probabilistic one.

Constants are not ranked (they are not reachable from the inputs); a gate fed by one sees a fixed
pseudo-rank per constant value, so it still takes part in the ordering. Nodes outside the input
cone are ignored.
"""

from __future__ import annotations

import hashlib
import heapq
from typing import Dict, Iterable, List, Optional, Tuple

__all__ = ['canonical_order', 'canonical_signature', 'canonical_hash', 'graphs_equal', 'self_test']

#: pseudo-ranks for the boolean constants: fixed, and below every real rank
_CONSTANT_RANK = {False: -1, True: -2}

Signature = Tuple[Tuple[int, str, Tuple[int, ...]], ...]


def _type_name(node) -> str:
    return type(node).__name__


def _is_constant(node) -> bool:
    from sxpat.graph.node import BoolConstant
    return isinstance(node, BoolConstant)


def _constant_rank(node) -> int:
    value = getattr(node, 'value', node)
    try:
        return _CONSTANT_RANK[bool(value)]
    except Exception:
        return _CONSTANT_RANK[False]


def _predecessor_names(node) -> Tuple[str, ...]:
    """The node's inputs in operand order (works for Operation, Identity and leaf nodes)."""
    operands = getattr(node, 'operands', None)
    return tuple(operands) if operands is not None else ()


def canonical_order(graph) -> Dict[str, int]:
    """Rank of every node in the canonical order (inputs 0..k-1, then greedy smallest key)."""
    nodes = {node.name: node for node in graph.nodes}
    ranks: Dict[str, int] = {}
    virtual: Dict[str, int] = {}
    next_rank = 0

    for name in graph.inputs_names:
        ranks[name] = next_rank
        next_rank += 1

    # constants resolve immediately, with a fixed pseudo-rank
    for (name, node) in nodes.items():
        if _is_constant(node):
            virtual[name] = _constant_rank(node)

    # unresolved predecessor counter + reverse edges, so a placement only touches its consumers
    pending: Dict[str, Tuple[str, ...]] = {}
    unresolved: Dict[str, int] = {}
    dependents: Dict[str, List[str]] = {}
    for (name, node) in nodes.items():
        if name in ranks or name in virtual:
            continue
        preds = tuple(p for p in _predecessor_names(node) if p in nodes)
        pending[name] = preds
        unresolved[name] = sum(1 for p in preds if p not in ranks and p not in virtual)
        for p in preds:
            if p not in virtual:
                dependents.setdefault(p, []).append(name)

    def key_of(name: str) -> Tuple[str, Tuple[int, ...]]:
        resolved = tuple(sorted(ranks[p] if p in ranks else virtual[p] for p in pending[name]))
        return (_type_name(nodes[name]), resolved)

    ready: List[Tuple[Tuple[str, Tuple[int, ...]], str]] = [
        (key_of(name), name) for (name, count) in unresolved.items() if count == 0
    ]
    heapq.heapify(ready)
    queued = {name for (_key, name) in ready}
    placed: set = set()

    while ready:
        _key, name = heapq.heappop(ready)
        queued.discard(name)
        if name in placed:  # already reachable through another path
            continue
        placed.add(name)
        ranks[name] = next_rank
        next_rank += 1
        for consumer in dependents.get(name, ()):
            unresolved[consumer] -= 1
            if unresolved[consumer] == 0 and consumer not in placed and consumer not in queued:
                heapq.heappush(ready, (key_of(consumer), consumer))
                queued.add(consumer)

    if len(placed) != len(pending):
        missing = sorted(set(pending) - placed)
        raise RuntimeError(f'canonical_order: cannot rank {len(missing)} node(s), '
                           f'the graph is not a DAG over the given inputs: {missing[:5]}')

    return ranks


def canonical_signature(graph, order: Optional[Dict[str, int]] = None) -> Signature:
    """Complete structural invariant: the ranked (type, predecessor ranks) sequence."""
    ranks = canonical_order(graph) if order is None else order
    nodes = {node.name: node for node in graph.nodes}
    rows: List[Tuple[int, str, Tuple[int, ...]]] = []
    for (name, rank) in sorted(ranks.items(), key=lambda item: item[1]):
        node = nodes[name]
        preds = tuple(sorted(ranks[p] for p in _predecessor_names(node) if p in ranks))
        rows.append((rank, _type_name(node), preds))
    # the mapping output index -> rank of the node carrying it is part of the circuit
    for (index, name) in enumerate(graph.outputs_names):
        if name in ranks:
            rows.append((-1 - index, 'output', (ranks[name],)))
    return tuple(rows)


def canonical_hash(graph, order: Optional[Dict[str, int]] = None) -> str:
    """Stable digest of `canonical_signature`: equal hashes mean isomorphic circuits."""
    signature = canonical_signature(graph, order)
    payload = '\n'.join(f'{rank}\t{kind}\t{",".join(str(p) for p in preds)}'
                        for (rank, kind, preds) in signature)
    return hashlib.sha256(payload.encode()).hexdigest()


def graphs_equal(graph_a, graph_b) -> bool:
    """Exact structural equality. O(N) once each canonical order is known (O(N log N) otherwise)."""
    return canonical_signature(graph_a) == canonical_signature(graph_b)


# --------------------------------------------------------------------------- self-test

def _renamed_copy(graph):
    """Same circuit, every internal node renamed: the hash must not move."""
    from sxpat.graph.graph import IOGraph

    mapping: Dict[str, str] = {}
    counter = 0
    for node in graph.nodes:
        if node.name in graph.inputs_names or node.name in graph.outputs_names:
            mapping[node.name] = node.name
        else:
            mapping[node.name] = f'zz{counter}'
            counter += 1
    rebuilt = []
    for node in graph.nodes:
        operands = getattr(node, 'operands', None)
        if operands is None:
            rebuilt.append(node.copy(name=mapping[node.name]))
        else:
            rebuilt.append(node.copy(name=mapping[node.name],
                                     operands=tuple(mapping[o] for o in operands)))
    return IOGraph(rebuilt, graph.inputs_names, graph.outputs_names)


def _reordered_copy(graph):
    """Same circuit, node list inserted in a different order: the hash must not move."""
    from sxpat.graph.graph import IOGraph

    return IOGraph(list(reversed(list(graph.nodes))), graph.inputs_names, graph.outputs_names)


def _with_commutative_operand_swap(graph):
    """Same circuit: an AND/OR seen with its operands the other way round is the same function."""
    from sxpat.graph.graph import IOGraph

    from sxpat.graph.node import And, Or

    rebuilt, swapped = [], False
    for node in graph.nodes:
        operands = getattr(node, 'operands', None)
        if (not swapped) and isinstance(node, (And, Or)) and len(operands) >= 2 \
                and len(set(operands)) > 1:
            rebuilt.append(node.copy(operands=(operands[1], operands[0], *operands[2:])))
            swapped = True
        else:
            rebuilt.append(node)
    return IOGraph(rebuilt, graph.inputs_names, graph.outputs_names) if swapped else None


def _with_gate_type_change(graph):
    """Different circuit: one gate computes the other function on the same inputs."""
    from sxpat.graph.graph import IOGraph

    from sxpat.graph.node import And, Or

    rebuilt, changed = [], False
    for node in graph.nodes:
        operands = getattr(node, 'operands', None)
        if (not changed) and isinstance(node, (And, Or)) and operands is not None:
            other = Or if isinstance(node, And) else And
            rebuilt.append(other(name=node.name, operands=operands))
            changed = True
        else:
            rebuilt.append(node)
    return IOGraph(rebuilt, graph.inputs_names, graph.outputs_names) if changed else None


def _with_rewire(graph):
    """Different circuit: one gate takes a different node as one of its inputs."""
    from sxpat.graph.graph import IOGraph

    # only system inputs are safe rewiring targets: they are never downstream, so no cycle
    all_names = list(graph.inputs_names)
    rebuilt, changed = [], False
    for node in graph.nodes:
        operands = getattr(node, 'operands', None)
        if (not changed) and operands is not None and node.name not in graph.outputs_names:
            replacement = next((name for name in all_names if name not in operands), None)
            if replacement is not None:
                rebuilt.append(node.copy(operands=(replacement, *operands[1:])))
                changed = True
                continue
        rebuilt.append(node)
    return IOGraph(rebuilt, graph.inputs_names, graph.outputs_names) if changed else None


def _with_swapped_inputs(graph):
    """Different circuit: two system inputs exchange places."""
    from sxpat.graph.graph import IOGraph

    inputs = list(graph.inputs_names)
    if len(inputs) < 2:
        return None
    inputs[0], inputs[1] = inputs[1], inputs[0]
    return IOGraph(list(graph.nodes), inputs, graph.outputs_names)


def self_test(loaders: Iterable[Tuple[str, object]]) -> List[str]:
    """Run the permutation test over (label, graph) pairs; returns the list of failures."""
    failures: List[str] = []
    for (label, graph) in loaders:
        try:
            base = canonical_hash(graph)
        except Exception as error:
            failures.append(f'{label}: hashing failed: {error}')
            continue
        if canonical_hash(graph) != base:
            failures.append(f'{label}: not deterministic')
        for (what, builder) in (('renamed copy', _renamed_copy),
                                ('reordered node list', _reordered_copy),
                                ('commutative operand swap', _with_commutative_operand_swap)):
            try:
                if canonical_hash(builder(graph)) != base:
                    failures.append(f'{label}: {what} changed the hash')
            except Exception as error:
                failures.append(f'{label}: {what} failed: {error}')
        for (what, builder) in (('gate type change', _with_gate_type_change),
                                ('rewired gate', _with_rewire),
                                ('swapped input order', _with_swapped_inputs)):
            try:
                mutated = builder(graph)
            except Exception as error:
                failures.append(f'{label}: {what} failed: {error}')
                continue
            if mutated is None:
                continue
            if canonical_hash(mutated) == base:
                failures.append(f'{label}: {what} did NOT change the hash')
            elif graphs_equal(graph, mutated):
                failures.append(f'{label}: graphs_equal disagrees with the hash on {what}')
    return failures


if __name__ == '__main__':
    import sys
    from types import SimpleNamespace

    from sxpat.newag import load_circuit_from_verilog

    paths = sys.argv[1:] or [
        'benchmarks/v/adder_i4_o3.v', 'benchmarks/v/adder_i8_o5.v',
        'benchmarks/v/mul_i4_o4.v', 'benchmarks/v/mul_i8_o8.v',
        'benchmarks/v/abs_diff_i6_o3.v', 'benchmarks/v/sad_i10_o4.v',
    ]
    runpaths = SimpleNamespace(temporary='output/tmp')
    loaded = [(path.rsplit('/', 1)[-1], load_circuit_from_verilog(path, runpaths)) for path in paths]
    problems = self_test(loaded)
    for line in problems:
        print('FAIL', line)
    print(f'{len(loaded)} circuits checked, {len(problems)} failure(s)')
    sys.exit(1 if problems else 0)
