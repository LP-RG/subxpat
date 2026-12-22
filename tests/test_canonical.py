"""The canonical graph hash must depend on the circuit's structure and on nothing else."""

from types import SimpleNamespace

import pytest

from sxpat.graph.canonical import canonical_hash, graphs_equal
from sxpat.graph.graph import IOGraph
from sxpat.graph.node import And, Or
from sxpat.newag import load_circuit_from_verilog

BENCHMARKS = [
    'benchmarks/v/adder_i4_o3.v',
    'benchmarks/v/adder_i8_o5.v',
    'benchmarks/v/mul_i4_o4.v',
    'benchmarks/v/mul_i8_o8.v',
    'benchmarks/v/abs_diff_i6_o3.v',
    'benchmarks/v/sad_i10_o4.v',
]


@pytest.fixture(scope='session')
def load(tmp_path_factory):
    run_paths = SimpleNamespace(temporary=str(tmp_path_factory.mktemp('runs')))

    def _load(path: str) -> IOGraph:
        return load_circuit_from_verilog(path, run_paths)

    return _load


@pytest.fixture(scope='session')
def graphs(load):
    return {path: load(path) for path in BENCHMARKS}


def renamed(graph: IOGraph) -> IOGraph:
    """Same circuit, every internal node renamed."""
    mapping, counter = {}, 0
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


def reordered(graph: IOGraph) -> IOGraph:
    """Same circuit, node list inserted in a different order."""
    return IOGraph(list(reversed(list(graph.nodes))), graph.inputs_names, graph.outputs_names)


def commutative_operand_swap(graph: IOGraph) -> IOGraph:
    """Same circuit: an AND/OR seen with its operands swapped is the same function."""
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


def gate_type_change(graph: IOGraph) -> IOGraph:
    """Different circuit: one gate computes the other function on the same inputs."""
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


def rewired(graph: IOGraph) -> IOGraph:
    """Different circuit: one gate takes a different system input."""
    inputs = list(graph.inputs_names)
    rebuilt, changed = [], False
    for node in graph.nodes:
        operands = getattr(node, 'operands', None)
        if (not changed) and operands is not None and node.name not in graph.outputs_names:
            replacement = next((name for name in inputs if name not in operands), None)
            if replacement is not None:
                rebuilt.append(node.copy(operands=(replacement, *operands[1:])))
                changed = True
                continue
        rebuilt.append(node)
    return IOGraph(rebuilt, graph.inputs_names, graph.outputs_names) if changed else None


def swapped_inputs(graph: IOGraph) -> IOGraph:
    """Different circuit: two system inputs exchange places."""
    inputs = list(graph.inputs_names)
    if len(inputs) < 2:
        return None
    inputs[0], inputs[1] = inputs[1], inputs[0]
    return IOGraph(list(graph.nodes), inputs, graph.outputs_names)


@pytest.mark.parametrize('path', BENCHMARKS)
def test_hash_is_deterministic(graphs, path):
    assert canonical_hash(graphs[path]) == canonical_hash(graphs[path])


@pytest.mark.parametrize('path', BENCHMARKS)
@pytest.mark.parametrize('builder', [renamed, reordered, commutative_operand_swap],
                         ids=['renamed', 'reordered', 'commutative-operand-swap'])
def test_presentation_does_not_change_the_hash(graphs, path, builder):
    original = graphs[path]
    same_circuit = builder(original)
    assert same_circuit is not None
    assert canonical_hash(same_circuit) == canonical_hash(original)
    assert graphs_equal(original, same_circuit)


@pytest.mark.parametrize('path', BENCHMARKS)
@pytest.mark.parametrize('builder', [gate_type_change, rewired, swapped_inputs],
                         ids=['gate-type-change', 'rewired', 'swapped-inputs'])
def test_structure_change_changes_the_hash(graphs, path, builder):
    original = graphs[path]
    different = builder(original)
    assert different is not None
    assert canonical_hash(different) != canonical_hash(original)
    assert not graphs_equal(original, different)
