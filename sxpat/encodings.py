from typing import Dict, Mapping, Optional, Sequence, Tuple

import collections
import dataclasses as dc
import enum
import json
import os
import re


__all__ = ['Encoding', 'Port', 'read_encodings', 'group_ports', 'output_weights']


class Encoding(enum.Enum):
    """
        How the bits of a port are read as a number.

        @authors: Vishal Rakhecha
    """

    UNSIGNED = 'unsigned'
    TWOS_COMPLEMENT = 'twos_complement'

    def weights(self, width: int) -> Tuple[int, ...]:
        """Weight of each bit, LSB first (eg. 1, 2, 4, -8 for 4-bit two's complement)."""
        weights = [2 ** i for i in range(width)]
        if self is Encoding.TWOS_COMPLEMENT:
            weights[-1] = -weights[-1]
        return tuple(weights)

    def value_of(self, bits: Sequence[bool]) -> int:
        return sum(w for (w, b) in zip(self.weights(len(bits)), bits) if b)


@dc.dataclass(frozen=True)
class Port:
    name: str
    bits: Tuple[str, ...]  # graph names, LSB first (eg. in0, in1, in2, in3)
    encoding: Encoding

    @property
    def is_output(self) -> bool:
        return self.bits[0].startswith('out')

    def value_of(self, bits: Sequence[bool]) -> int:
        return self.encoding.value_of(bits)


def read_encodings(verilog_path: str) -> Dict[str, Encoding]:
    """
        Read the encoding of each port from the `.meta` file next to the benchmark,
        eg. `{"r": {"encoding": "twos_complement"}}` in `signed_adder_i8_o5.meta`.
        Ports that are not in the file (or all of them, if there is no file) are unsigned.

        @authors: Vishal Rakhecha
    """

    encodings = collections.defaultdict(lambda: Encoding.UNSIGNED)

    meta_path = os.path.splitext(verilog_path)[0] + '.meta'
    if os.path.exists(meta_path):
        with open(meta_path) as f:
            for (port, description) in json.load(f).items():
                encodings[port] = Encoding(description['encoding'])

    return encodings


_BIT_PATTERN = re.compile(r'^\\?(\w+)(?:\[(\d+)\])?$')


def group_ports(labels: Mapping[str, str], encodings: Mapping[str, Encoding]) -> Tuple[Port, ...]:
    """
        Group the bits of the circuit into ports, using the labels returned by
        `synthesize_verilog_to_notand_gate_level` (eg. `\\a[0]` -> `in0`).

        @authors: Vishal Rakhecha
    """

    bits: Dict[str, Dict[int, str]] = collections.defaultdict(dict)
    for (yosys_name, label) in labels.items():
        (port, index) = _BIT_PATTERN.match(yosys_name).groups()
        bits[port][int(index or 0)] = label

    if (unknown := set(encodings) - set(bits)):
        raise ValueError(f'The .meta file describes {sorted(unknown)}, but the circuit only has ports {list(bits)}.')

    return tuple(
        Port(port, tuple(port_bits[i] for i in sorted(port_bits)), encodings.get(port, Encoding.UNSIGNED))
        for (port, port_bits) in bits.items()
    )


def output_weights(ports: Sequence[Port], outputs_names: Sequence[str]) -> Optional[Tuple[int, ...]]:
    """
        The weight of each circuit output, in the order of `outputs_names`.
        Returns None if all outputs are unsigned: they are then read as one unsigned integer, as before.

        @authors: Vishal Rakhecha
    """

    outputs = [p for p in ports if p.is_output]
    if all(p.encoding is Encoding.UNSIGNED for p in outputs):
        return None

    # with several output ports the error is computed on all outputs as one number,
    # which only makes sense if they are all unsigned
    if len(outputs) > 1:
        raise NotImplementedError(f'Several output ports ({[p.name for p in outputs]}) are only supported if all of them are unsigned.')

    (port,) = outputs
    weight_of = dict(zip(port.bits, port.encoding.weights(len(port.bits))))
    return tuple(weight_of[name] for name in outputs_names)
