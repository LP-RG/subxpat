from typing import Dict, Sequence, Tuple

import collections
import enum
import json
import os


__all__ = ['Encoding', 'read_encodings']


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
