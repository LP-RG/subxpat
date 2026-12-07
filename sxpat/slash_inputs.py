"""
:authors: Lorenzo Spada
"""

from __future__ import annotations
from typing import Callable, List, Literal, Optional, Sequence, Tuple

import os
from os.path import join as path_join

from sxpat.converting import VerilogExporter
from sxpat.definitions.templates.InputsReplace import InputsReplace
from sxpat.graph.graph import IOGraph
from sxpat.newag import load_circuit_from_verilog
from sxpat.solvers import get_specialized as get_solver
from sxpat.specifications import SlashType, Specifications
from sxpat.utils.print import pprint
from sxpat.utils.timer import default_counter


__all__ = ['remove_inputs']


# number of groups the inputs of a benchmark are split into when slashing
# NOTE: this is benchmark specific, a more general strategy should be investigated
INPUT_GROUPS: dict[str, int] = {
    'abs_diff': 2,
    'adder': 2,
    'madd': 3,
    'mul': 2,
    'sad': 5,
    # EPFL arithmetic benchmarks (`benchmarks/epfl/arithmetic`)
    'div': 2,       # a[0..63], b[0..63]
    'hyp': 2,       # a[0..127], b[0..127]
    'log2': 1,      # a[0..31]
    'max': 4,       # in0[0..127], in1[0..127], in2[0..127], in3[0..127]
    'sin': 1,       # a[0..23]
    'sqrt': 1,      # a[0..127]
    'square': 1,    # a[0..63]
    # EPFL random/control benchmarks (`benchmarks/epfl/random_control`)
    'arbiter': 2,   # priority[0..127], req[0..127]
    'dec': 1,       # count[0..7]
    'i2c': 1,       # 147 one-bit ports
    'int2float': 1, # B[0..10]
    'mem_ctrl': 1,  # 1204 one-bit ports
    'priority': 1,  # A[0..127]
    'router': 2,    # dest_x[0..29], dest_y[0..29]
    'voter': 1,     # A[0..1000]
}

# end of each group in the flat input order (`in0..in{n-1}`), for the benchmarks whose
# input buses are not all equally wide: their split cannot be written as a group count
# without cutting through a bus. These take precedence over INPUT_GROUPS.
# NOTE: as above, benchmark specific and hardcoded on purpose, until a general strategy
#       (deriving the buses from the source Verilog) is investigated.
INPUT_BOUNDARIES: dict[str, Tuple[int, ...]] = {
    'bar': (128, 135),      # a[0..127], shift[0..6]
    'cavlc': (5, 8, 10),    # totalcoeffs[0..4], ctable[0..2], trailingones[0..1]
    'ctrl': (5, 7),         # opcode[0..4], op_ext[0..1]
}


def input_boundaries(benchmark_name: str, inputs: int) -> Tuple[int, ...]:
    """
    Returns the end of each input group of the given benchmark, in the flat input order.

    A benchmark is looked up in `INPUT_BOUNDARIES` first (explicit boundaries), then in
    `INPUT_GROUPS` (that many equally wide groups, the last one taking the remainder).
    Unknown benchmarks are treated as a single group.
    """

    benchmark = os.path.basename(benchmark_name)

    for name, boundaries in INPUT_BOUNDARIES.items():
        if benchmark.startswith(name):
            if boundaries[-1] != inputs:
                raise ValueError(
                    f'The boundaries of benchmark {benchmark!r} end at {boundaries[-1]} '
                    f'but the circuit has {inputs} inputs'
                )
            return boundaries

    for name, groups in INPUT_GROUPS.items():
        if benchmark.startswith(name):
            if groups > inputs:
                # the benchmark is narrower than its group count: keep the groups empty
                # rather than merging them, so that the pass slashes nothing (the caller
                # starts from the narrowest group, which is zero-wide here)
                pprint.warning(
                    f'Benchmark {benchmark!r} has {inputs} inputs, fewer than its {groups} '
                    f'input groups, so the slash pass will not slash any input'
                )
                return tuple([0] * (groups - 1) + [inputs])
            chunk_size = inputs // groups
            return tuple([chunk_size * (_group + 1) for _group in range(groups - 1)] + [inputs])

    pprint.warning(f'Unknown benchmark {benchmark!r}, defaulting to a single input group for the slash pass')
    return (inputs,)


def _selected_nodes(inputs_per_group: int, boundaries: Sequence[int]) -> List[str]:
    """
    Given a circuit and the wanted number of inputs to remove from each group,
    returns the names of the inputs to slash.

    The inputs are split at `boundaries`; the first `inputs_per_group` inputs of each
    group are selected.
    """

    starts = (0, *boundaries[:-1])
    return [
        f'in{start + offset}'
        for (start, stop) in zip(starts, boundaries)
        for offset in range(min(inputs_per_group, stop - start))
    ]


def calculate(exact: IOGraph, specs_obj: Specifications, inputs_per_group: int, boundaries: Sequence[int]
              ) -> tuple[Literal[True], bool] | tuple[Literal[False], None]:
    """
    Attempts to replace `inputs_per_group` inputs of each group with a single
    shared boolean value.

    :returns: whether the replacement keeps the circuit within `error_for_slash`
        of the original, and (if so) the boolean value to use.
    """

    selected_nodes = _selected_nodes(inputs_per_group, boundaries)
    p_graph, c_graph = InputsReplace.define(exact, specs_obj, selected_nodes)
    status, model = get_solver(specs_obj).solve((exact, p_graph, c_graph), specs_obj)

    if status == 'sat':
        return (True, model['constant_ID'])  # always valid # pyright: ignore
    return (False, None)


def slash_iteratively(exact: IOGraph, specs_obj: Specifications, boundaries: Sequence[int]
                      ) -> Tuple[List[str], bool]:
    """
    Slashes as many inputs as possible (uniformly across the groups) while keeping
    the resulting circuit within `error_for_slash` of the original.

    The search starts from the narrowest group, so that the same number of inputs is
    slashed in every group instead of spilling from one into the next.

    :returns: the names of the slashed inputs and the boolean value they are tied to.
    """

    starts = (0, *boundaries[:-1])
    inputs_per_group = min(stop - start for (start, stop) in zip(starts, boundaries))
    while inputs_per_group > 0:
        # one solver script per attempt, so that `--debug` keeps every query
        # (the scripts are named after `sub_iteration`, which would otherwise collide)
        specs_obj.sub_iteration = f'slash{inputs_per_group}'
        status, constant = calculate(exact, specs_obj, inputs_per_group, boundaries)
        if status:
            return (
                _selected_nodes(inputs_per_group, boundaries),
                constant,  # always valid # type: ignore
            )
        inputs_per_group -= 1

    return ([], False)


SLASH_STRATEGIES: dict[SlashType, Callable[[IOGraph, Specifications, Sequence[int]], Tuple[List[str], bool]]] = {
    SlashType.SLASH_INPUT_ITERATIVE: slash_iteratively,
}


def _slash_graph(exact: IOGraph, selected_nodes: Sequence[str], constant: bool) -> IOGraph:
    """
    Builds the circuit resulting from replacing the selected inputs with the given constant.

    All the original inputs are kept (the slashed ones become unused), so that the
    resulting circuit shares its input space with the original one and the error
    between the two can be evaluated.
    """

    graph = InputsReplace.build(exact, selected_nodes, replace_output=False, replace_with_constant=constant)
    return IOGraph(graph.nodes, graph.inputs_names, graph.outputs_names)


def _slash_error(exact: IOGraph, slashed: IOGraph, specs_obj: Specifications) -> int:
    """Evaluates the maximum error between the exact circuit and the slashed one."""

    from sxpat.xplore import error_evaluation
    return error_evaluation(exact, slashed, specs_obj)


def remove_inputs(specs_obj: Specifications) -> Tuple[str, int]:
    """
    Runs the "slash of inputs" pass on the exact benchmark and exports the
    resulting circuit in Verilog format.

    :param benchmark_name: the name of the original benchmark, used to determine
        the input grouping (as `specs_obj.exact_benchmark` points to the stored copy).
    :returns: the path of the generated Verilog file and the maximum error between
        the exact circuit and the slashed one.
    """

    # load the exact circuit
    exact = load_circuit_from_verilog(specs_obj.exact_benchmark, specs_obj.path.run)

    if specs_obj.error_for_slash is None:
        raise ValueError('The slash pass requires an error threshold, set `--error-for-slash`')

    # determine the strategy and the input groups
    boundaries = input_boundaries(specs_obj.benchmark_name, len(exact.inputs_names))
    strategy = SLASH_STRATEGIES[specs_obj.slash]

    # find the inputs to slash
    start = default_counter()
    selected_nodes, constant = strategy(exact, specs_obj, boundaries)
    pprint.info2(f'slash of inputs: slashed {len(selected_nodes)}/{len(exact.inputs_names)} inputs '
                 f'to {int(constant)} {selected_nodes} '
                 f'(input groups end at {", ".join(str(_b) for _b in boundaries)}) '
                 f'in {default_counter() - start:.2f}s')

    # build the slashed circuit (sharing the inputs with the exact one) and evaluate it
    slashed = _slash_graph(exact, selected_nodes, constant)
    error = _slash_error(exact, slashed, specs_obj)

    # export the slashed circuit in Verilog format
    # NOTE: all the original inputs are kept (the slashed ones are unused), so that the
    #       circuit keeps the same input space as the exact one throughout the pipeline
    circuit_id = 'gen_slash'
    verilog_path = path_join(specs_obj.path.run.verilog, f'{circuit_id}.v')
    VerilogExporter.to_file(
        slashed, verilog_path,
        VerilogExporter.Info(model_number=0),
    )

    return (verilog_path, error)
