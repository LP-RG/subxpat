from sxpat.graph.graph import IOGraph
from sxpat.specifications import Paths

from os.path import join as path_join
from sxpat.utils.names import extract_name

from . import aiger
from . import verilog
from . import dot


__all__ = ['aiger', 'verilog', 'dot', 'load_circuit']


def load_circuit(circuit_verilog_path: str, run_paths: Paths.RunFiles) -> IOGraph:
    circuit_name = extract_name(circuit_verilog_path)

    # convert verilog to aiger
    aiger.convert_verilog_to_aiger(
        circuit_verilog_path,
        tmp_aig := path_join(run_paths.temporary, f'{circuit_name}.aig'),
    )

    # load ports order
    ports_order = [_p.name for _p in verilog.load_verilog_ports(circuit_verilog_path)]

    # load aiger
    iog = aiger.load_aiger(tmp_aig, ports_order)

    return iog
