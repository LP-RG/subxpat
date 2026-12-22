"""The pattern/logic labelling engine runner: patterns recognise structure, logics give weights."""

from __future__ import annotations

from typing import Dict, Optional, Sequence

import networkx as nx

from sxpat.graph.graph import IOGraph
from sxpat.labelling import patterns as patterns_engine
from sxpat.labelling.labelling import Labelling
from sxpat.labelling.sampling import SamplingLabeler
from sxpat.specifications import LabelingRelativeTo, LabelingType, Specifications


class _GraphView:
    """What the pattern/logic engine needs from an `IOGraph`: names, neighbours, output index."""

    def __init__(self, graph: IOGraph):
        self._graph = graph
        self.outputs = {node.name for node in graph.outputs}

    def successors(self, name: str) -> Sequence[str]:
        return [node.name for node in self._graph.successors(name)]

    def predecessors(self, name: str) -> Sequence[str]:
        return [node.name for node in self._graph.predecessors(name)]

    def output_index(self, name: str) -> int:
        return int(name[3:])


def label_with_patterns(
    exact_graph: IOGraph,
    current_graph: IOGraph,
    et: int,
    specs_obj: Specifications,
    config: patterns_engine.RuleConfig,
    labeller: Optional[Labelling] = None,
    sampler: Optional[SamplingLabeler] = None,
    skip_at_output: bool = True,
) -> Dict[str, int]:
    """Same contract as :func:`sxpat.labelling.legacy.fast_labeling`, with rules from the engine.

    A pattern recognises structure and a logic produces the weight; the engine collects every
    match once and then schedules the logics by dependency, so a solution that no logic can fill
    is the only one that reaches the solver (or the sampler). Which rules run, and at which
    threshold, is entirely `config` -- see :mod:`sxpat.labelling.patterns` for the ladder.
    """
    column = 'min' if specs_obj.labeling in (LabelingType.MIN, LabelingType.SAMPLE_MIN) else 'max'
    relative_to_origin = specs_obj.labeling_relative_to == LabelingRelativeTo.ORIGIN
    view = _GraphView(current_graph)

    order = list(nx.topological_sort(current_graph._inner))
    simple_max, simple_min = patterns_engine.simple_bounds(current_graph)

    # the same pruning `fast_labeling` does: only the ancestors of the outputs that can still
    # matter for `et` are labelled at all
    relevant = set(view.outputs)
    for name in view.outputs:
        if relative_to_origin or 2 ** int(name[3:]) <= et:
            relevant |= nx.ancestors(current_graph._inner, name)
    # gates only. Inputs, outputs AND constants are not labelled: mode 6's own threshold excludes
    # all three when it takes `min_weight`, so a constant (or input) label of 1 would otherwise
    # become the running minimum the prune compares against and drop every gate above the smallest
    # bit -- which is what collapsed the labelled set to a single node at iteration 2.
    excluded = (
        set(current_graph.outputs_names)
        | set(current_graph.inputs_names)
        | {node.name for node in current_graph.constants}
    )
    relevant = {n for n in relevant if n not in excluded}

    # what inverting an output costs: `2**i` relative to the current circuit; relative to the
    # origin it has to be computed, and that is exactly the "invert this node's output" fault
    # Every label in the map is the FREE label, outputs included: the output becomes a fresh
    # boolean (its driver is ignored), which is exactly the freedom a cut gives it. The inverted
    # value is a different quantity -- one of the two values the free choice can take -- and using
    # it here is what made the copy across an output edge over-estimate the minimum.
    output_weights: Dict[int, int] = {}
    # relative to the previous circuit freeing an output costs exactly its bit (closed form);
    # relative to the origin it has to be labelled, and the answer is not `2**i` because the
    # deviation already present in the current circuit is part of it
    if labeller is not None and relative_to_origin:
        free_outputs = Labelling(
            exact_graph, current_graph, specs_obj,
            minimise=column == 'min', use_functions=True, fault=Labelling.FREE_OUTPUT_FAULT,
        )
        for name in view.outputs:
            output_weights[int(name[3:])] = free_outputs.label_node(name)
    else:
        output_weights = {int(name[3:]): 2 ** int(name[3:]) for name in view.outputs}
    specs_obj.outputs_weights = ({name: output_weights[int(name[3:])] for name in view.outputs}
                                 if relative_to_origin else None)
    # the seeds must agree with those weights: a rule copying from an output (SimpleNot on a node
    # whose only consumer is an output) would otherwise read the closed-form `2**i` and lose the
    # deviation the current circuit already carries relative to the origin
    seeds = {name: output_weights.get(int(name[3:]), 2 ** int(name[3:])) for name in view.outputs}

    def solve(name: str) -> int:
        # a node driving one output alone is exactly that output's bit, no query needed
        if skip_at_output:
            successors = view.successors(name)
            if len(successors) == 1 and successors[0] in view.outputs:
                return 2 ** int(successors[0][3:])
        if sampler is not None:
            return sampler.label_node(name)
        assert labeller is not None
        return labeller.label_node(name)

    weights, _ = patterns_engine.schedule(
        list(reversed(order)),
        lambda pattern, name: patterns_engine.PATTERNS[pattern](view, name),
        column=column, et=et, config=config,
        simple_max=simple_max, simple_min=simple_min,
        seeds=seeds, solve=solve, relevant=relevant, output_weights=output_weights,
    )
    # the same contract as `fast_labeling`: the map holds the labelled GATES -- inputs are skipped
    # and the outputs are only seeds here, never part of the result (an extraction mode reading the
    # output weights would otherwise see keys that the old path never produced: measured on
    # `--extraction-mode=100`, which changed its answer for that reason alone)
    # ...and in the graph's own order, so the dict keeps a deterministic, topology-derived insertion
    # order instead of the order the logics happened to fill it in
    return {name: weights[name] for name in order
            if name in weights
            and name not in view.outputs
            and name[:2] != 'in'}
