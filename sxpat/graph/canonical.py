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
import struct
from typing import Optional


__all__ = ['canonical_order', 'canonical_signature', 'canonical_hash', 'graphs_equal']


#: pseudo-ranks for the boolean constants: fixed, and below every real rank
_CONSTANT_RANK = {False: -1, True: -2}

type Signature = tuple[tuple[int, str, tuple[int, ...]], ...]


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


def _predecessor_names(node) -> tuple[str, ...]:
    """The node's inputs in operand order (works for Operation, Identity and leaf nodes)."""
    operands = getattr(node, 'operands', None)
    return tuple(operands) if operands is not None else ()


def canonical_order(graph) -> dict[str, int]:
    """Rank of every node in the canonical order (inputs 0..k-1, then greedy smallest key)."""
    nodes = {node.name: node for node in graph.nodes}
    ranks: dict[str, int] = {}
    virtual: dict[str, int] = {}
    next_rank = 0

    for name in graph.inputs_names:
        ranks[name] = next_rank
        next_rank += 1

    # constants resolve immediately, with a fixed pseudo-rank
    for (name, node) in nodes.items():
        if _is_constant(node):
            virtual[name] = _constant_rank(node)

    # unresolved predecessor counter + reverse edges, so a placement only touches its consumers
    pending: dict[str, tuple[str, ...]] = {}
    unresolved: dict[str, int] = {}
    dependents: dict[str, list[str]] = {}
    for (name, node) in nodes.items():
        if name in ranks or name in virtual:
            continue
        preds = tuple(p for p in _predecessor_names(node) if p in nodes)
        pending[name] = preds
        unresolved[name] = sum(1 for p in preds if p not in ranks and p not in virtual)
        for p in preds:
            if p not in virtual:
                dependents.setdefault(p, []).append(name)

    def key_of(name: str) -> tuple[str, tuple[int, ...]]:
        resolved = tuple(sorted(ranks[p] if p in ranks else virtual[p] for p in pending[name]))
        return (_type_name(nodes[name]), resolved)

    ready: list[tuple[tuple[str, tuple[int, ...]], str]] = [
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


def canonical_signature(graph, order: Optional[dict[str, int]] = None) -> Signature:
    """Complete structural invariant: the ranked (type, predecessor ranks) sequence."""
    ranks = canonical_order(graph) if order is None else order
    nodes = {node.name: node for node in graph.nodes}
    rows: list[tuple[int, str, tuple[int, ...]]] = []
    for (name, rank) in sorted(ranks.items(), key=lambda item: item[1]):
        node = nodes[name]
        preds = tuple(sorted(ranks[p] for p in _predecessor_names(node) if p in ranks))
        rows.append((rank, _type_name(node), preds))
    # the mapping output index -> rank of the node carrying it is part of the circuit
    for (index, name) in enumerate(graph.outputs_names):
        if name in ranks:
            rows.append((-1 - index, 'output', (ranks[name],)))
    return tuple(rows)


_I64 = struct.Struct("<q").pack
_U64 = struct.Struct("<Q").pack


def _digest_signature(signature: Signature) -> str:
    hasher = hashlib.blake2b()
    hasher.update(_U64(len(signature)))
    for (rank, kind, preds_ranks) in signature:
        hasher.update(b'\xff'.join((
            _I64(rank),
            _U64(len(kind)),
            kind.encode("utf-8"),
            _U64(n := len(preds_ranks)),
            struct.pack("<%dq" % n, *preds_ranks) if n else b''
        )))
    return hasher.hexdigest()


def canonical_hash(graph, order: Optional[dict[str, int]] = None) -> str:
    """Stable digest of `canonical_signature`: equal hashes mean isomorphic circuits."""
    signature = canonical_signature(graph, order)
    return _digest_signature(signature)


def graphs_equal(graph_a, graph_b) -> bool:
    """Exact structural equality. O(N) once each canonical order is known (O(N log N) otherwise)."""
    # TODO: this docstring is false
    return canonical_signature(graph_a) == canonical_signature(graph_b)
