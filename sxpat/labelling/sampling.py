"""Sampling labeller: label a node by the output difference a few input assignments show."""

from __future__ import annotations

import random
from typing import Dict, Mapping, Optional, Sequence

from sxpat.graph.graph import IOGraph
from sxpat.graph.node import And, BoolConstant, BoolVariable, Identity, Implies, Not, Or, Xnor, Xor


def evaluate_samples(graph: IOGraph, input_masks: Mapping[str, int], n_samples: int,
                     flip_name: Optional[str] = None) -> Dict[str, int]:
    """Evaluate `graph` once per sample, all in parallel.

    Every node value is a bitmask whose bit `s` is the node's value under sample `s`, so boolean
    operations map to bitwise ones. If `flip_name` is given that node's value is negated, so its
    whole downstream cone sees the flipped value (a broken node).
    """
    all_ones = (1 << n_samples) - 1

    values: Dict[str, int] = {}
    for node in graph.nodes:  # topological order
        if isinstance(node, BoolVariable):
            value = input_masks.get(node.name, 0)
        elif isinstance(node, BoolConstant):
            value = all_ones if node.value else 0
        elif isinstance(node, Not):
            value = ~values[node.operands[0]]
        elif isinstance(node, And):
            value = all_ones
            for operand in node.operands: value &= values[operand]
        elif isinstance(node, Or):
            value = 0
            for operand in node.operands: value |= values[operand]
        elif isinstance(node, Xor):
            value = 0
            for operand in node.operands: value ^= values[operand]
        elif isinstance(node, Xnor):
            value = all_ones
            for operand in node.operands: value ^= values[operand]
        elif isinstance(node, Implies):
            (antecedent, consequent) = node.operands
            value = ~(values[antecedent] & ~values[consequent])
        elif isinstance(node, Identity):
            value = values[node.operands[0]]
        else:
            raise ValueError(f'Cannot evaluate node of unsupported type: {type(node).__name__} ({node.name!r})')

        values[node.name] = (~value if node.name == flip_name else value) & all_ones

    return values


def sample_outputs(values: Mapping[str, int], outputs_names: Sequence[str], n_samples: int) -> list[int]:
    """Decode per-node values into the integer output value of each sample (as `ToInt` would)."""
    outputs = [0] * n_samples
    for name in outputs_names:
        bit_weight = 1 << int(name[3:])
        mask = values[name]
        for sample in range(n_samples):
            if (mask >> sample) & 1:
                outputs[sample] += bit_weight
    return outputs


class SamplingLabeler:
    """Label nodes by sampling.

    A node's weight is the maximum (or minimum) absolute difference between the integer outputs
    of the reference circuit and of the current circuit with the node broken, over a set of input
    assignments.

    Mirroring the exact labelling, the minimising variant ignores the assignments under which the
    break has no effect, so it returns the smallest non-zero difference.

    The two corners (all-zero and all-one) are always evaluated; `n_samples` further assignments
    are drawn uniformly at random without replacement. Sampling is deterministic for a given seed
    (`None` draws a non-deterministic seed), and exact whenever `n_samples` covers every assignment.
    """

    def __init__(self, reference_graph: IOGraph, current_graph: IOGraph,
                 n_samples: int, seed: Optional[int], minimise: bool = False) -> None:
        self.reference_graph = reference_graph
        self.current_graph = current_graph
        self.n_samples = max(1, n_samples)
        self.minimise = minimise
        self._random = random.Random(seed)
        self._weights: Dict[str, int] = {}
        # lazily computed (they only depend on the graphs, not on the node)
        self._reference_outputs: Optional[list[int]] = None
        self._input_masks: Mapping[str, int] = {}

    def label_node(self, cur_node: str) -> int:
        if cur_node not in self._weights:
            self._weights[cur_node] = self._label(cur_node)
        return self._weights[cur_node]

    def _assignments(self, n_inputs: int) -> list[int]:
        # assignments of the inputs, encoded as integers (bit `i` -> `inputs[i]`)
        total = 1 << n_inputs
        if total <= 2:
            # the corners already cover every assignment
            return list(range(total))
        if self.n_samples >= total - 2:
            # the sample budget covers every assignment: enumerate exactly
            return list(range(total))
        # `sample` over a `range` needs its length, which overflows C ssize_t once there are 64
        # inputs or more (2**64 assignments), so draw the patterns directly instead: same
        # distribution -- distinct non-corner assignments -- without the size limit.
        bits = (total - 1).bit_length()
        chosen: Dict[int, None] = {}
        while len(chosen) < self.n_samples:
            candidate = self._random.getrandbits(bits)
            if candidate == 0 or candidate >= total - 1:
                continue
            chosen[candidate] = None
        return [0, total - 1, *chosen]

    def _prepare(self) -> int:
        if self._reference_outputs is not None:
            return len(self._reference_outputs)

        inputs_names = self.current_graph.inputs_names
        assignments = self._assignments(len(inputs_names))
        n_samples = len(assignments)

        # transpose the assignments into a per-input bitmask (bit `s` -> sample `s`)
        input_masks = {name: 0 for name in inputs_names}
        for (sample, assignment) in enumerate(assignments):
            for (i, name) in enumerate(inputs_names):
                if (assignment >> i) & 1:
                    input_masks[name] |= 1 << sample

        self._input_masks = input_masks
        self._reference_outputs = sample_outputs(
            evaluate_samples(self.reference_graph, input_masks, n_samples),
            self.reference_graph.outputs_names, n_samples,
        )
        return n_samples

    def _label(self, cur_node: str) -> int:
        n_samples = self._prepare()

        broken = sample_outputs(
            evaluate_samples(self.current_graph, self._input_masks, n_samples, flip_name=cur_node),
            self.current_graph.outputs_names, n_samples,
        )

        errors = [abs(r - b) for (r, b) in zip(self._reference_outputs, broken)]
        if not self.minimise:
            value = max(errors)
        else:
            # the minimising variant mirrors the exact labelling: the smallest non-zero error
            non_zero = [error for error in errors if error > 0]
            value = min(non_zero) if non_zero else 0
        if value:
            return value
        # A label of 0 says "none of the sampled assignments saw a change", which is an artefact
        # of sampling rather than a free break (the exact labelling would have found the error the
        # samples missed). Report the largest possible error instead: 2**outputs - 1. A zero would
        # otherwise become subgraph extraction's own budget, since mode 6 takes its threshold from
        # the minimum weight in the circuit.
        return (1 << len(self.current_graph.outputs_names)) - 1
