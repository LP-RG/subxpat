"""The level-0 labeller: walk up from the outputs, labelling only what can still matter for `et`."""

from __future__ import annotations

from typing import Dict, Optional

from sxpat.graph.graph import IOGraph
from sxpat.graph.node import BoolConstant, BoolVariable
from sxpat.labelling.labelling import Labelling
from sxpat.labelling.sampling import SamplingLabeler
from sxpat.specifications import LabelingRelativeTo, Specifications

#: a node whose weight is below `et / IMPRECISION` hands it to its single-child ancestors
IMPRECISION = 10


def fast_labeling(
    current_graph: IOGraph, et: int, specs_obj: Specifications,
    skip_at_output: bool = True,
    labeller: Optional[Labelling] = None,
    sampler: Optional[SamplingLabeler] = None,
) -> Dict[str, int]:
    """Compute the weights of the `current_graph` nodes.

    Nodes are visited starting from the outputs and moving upwards; a node is only labelled when
    its own weight can still influence the error threshold `et`.

    :param skip_at_output: if `True`, nodes driving an output are not labelled, as their weight
        is exactly the output's weight.
    :param labeller: if given, weights come from this `Labelling` instead of an exact QBF query.
    :param sampler: if given, weights come from sampling instead (takes precedence over `labeller`).
    """
    weights: Dict[str, int] = {}
    stack: list[str] = []
    visited: set[str] = set()

    def propagate_imprecise_cases(start_node: str, value: int) -> None:
        # propagate `value` up through single-child ancestors, either because the current weight
        # is already negligible w.r.t. `et`, or because the ancestor has no other children
        st = [start_node]
        while len(st):
            cur_node = st.pop()
            imprecise = value <= et / IMPRECISION
            single_child = (
                len(current_graph.predecessors(cur_node)) == 1
                and len(current_graph.successors(current_graph.predecessors(cur_node)[0])) == 1
            )
            if imprecise or single_child:
                for pred in current_graph.predecessors(cur_node):
                    if len(current_graph.successors(pred.name)) == 1:
                        weights[pred.name] = value
                        st.append(pred.name)

    # seed the exploration with the ancestors of the outputs that can affect `et`
    for node in reversed(current_graph.outputs):
        value = 2 ** int(node.name[3:])

        for x in current_graph.predecessors(node):
            if (value <= et) or specs_obj.labeling_relative_to == LabelingRelativeTo.ORIGIN:
                stack.append(x.name)
                visited.add(x.name)

    while len(stack):
        cur_node = stack.pop()
        if cur_node[:2] == 'in':
            continue
        # a constant is not a label: it has no weight of its own, and letting it into the map
        # poisons the running minimum (a constant attached to an output used to read as 1)
        if isinstance(current_graph[cur_node], (BoolConstant, BoolVariable)):
            continue

        if cur_node in weights:
            for succ in current_graph.predecessors(cur_node):
                if succ.name not in visited:
                    stack.append(succ.name)
                    visited.add(succ.name)
            continue

        if (
            len(current_graph.successors(cur_node)) == 1
            and current_graph.successors(cur_node)[0] in current_graph.outputs
            and skip_at_output
        ):
            value = 2 ** int(current_graph.successors(cur_node)[0].name[3:])
        else:
            if sampler is not None:
                value = sampler.label_node(cur_node)
            else:
                assert labeller is not None
                value = labeller.label_node(cur_node)

        weights[cur_node] = value

        propagate_imprecise_cases(cur_node, value)

        for succ in current_graph.predecessors(cur_node):
            if succ.name not in visited:
                stack.append(succ.name)
                visited.add(succ.name)

    return weights
