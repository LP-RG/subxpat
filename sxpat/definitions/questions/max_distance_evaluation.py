from typing import Optional, Sequence, Tuple

import itertools as it

from sxpat.converting import set_prefix
from sxpat.definitions.distances import AbsoluteDifferenceOfEncodedInteger
from sxpat.graph import *
from sxpat.graph.node import ToInt, AbsDiff, Max, PlaceHolder, Target


__all__ = ['MaxDistanceEvaluation']


class MaxDistanceEvaluation:

    @classmethod
    def define(cls, circuit: IOGraph, output_weights: Optional[Sequence[int]] = None) -> Tuple[IOGraph, CGraph]:
        """If `output_weights` is not given, the outputs are read as an unsigned integer."""

        a_graph: SGraph = set_prefix(circuit, 'a_')

        template_graph = IOGraph(
            (n for n in a_graph.nodes),
            a_graph.inputs_names, a_graph.outputs_names,
        )

        if output_weights is None:
            values = [
                cur_int := ToInt('cur_int', operands=circuit.outputs_names),
                tem_int := ToInt('tem_int', operands=template_graph.outputs_names),
            ]
        else:
            values = [
                *(cur_nodes := AbsoluteDifferenceOfEncodedInteger.value_nodes('cur_int', circuit.outputs_names, output_weights)),
                *(tem_nodes := AbsoluteDifferenceOfEncodedInteger.value_nodes('tem_int', template_graph.outputs_names, output_weights)),
            ]
            (cur_int, tem_int) = (cur_nodes[-1], tem_nodes[-1])

        others = [
            *values,
            abs_diff := AbsDiff('error', operands=(cur_int, tem_int,)),
            maximize := Max('maximize', operands=(abs_diff,))
        ]

        constraint_graph = CGraph(
            it.chain(
                # placeholders
                (PlaceHolder(name) for name in it.chain(
                    circuit.outputs_names,
                    template_graph.outputs_names
                )),
                others,
                [Target.of(abs_diff),]
            )
        )

        return (template_graph, constraint_graph)
