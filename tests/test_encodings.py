"""Run from the repository root with: python3 -m unittest discover tests"""

import os
import tempfile
import unittest

from sxpat.encodings import Encoding, Port, group_ports, output_weights, read_encodings
from sxpat.utils.formats.verilog import synthesize_verilog_to_notand_gate_level


BENCHMARKS = os.path.join(os.path.dirname(__file__), '..', 'benchmarks', 'v')
SIGNED_ADDER = os.path.join(BENCHMARKS, 'signed_adder_i8_o5.v')
ADDER = os.path.join(BENCHMARKS, 'adder_i8_o5.v')

# what Yosys writes for a 2-bit input a, a 1-bit input s and a 2-bit output r
YOSYS_OUTPUT = r'''module top(\a[0] , \a[1] , s, \r[0] , \r[1] );
  input \a[0] ;
  input \a[1] ;
  input s;
  output \r[0] ;
  output \r[1] ;
  assign \r[0]  = \a[0] ;
  assign \r[1]  = s;
endmodule
'''


def bits(value, width):
    return [bool((value >> i) & 1) for i in range(width)]


class TestEncoding(unittest.TestCase):

    def test_values(self):
        for width in range(1, 7):
            for x in range(2 ** width):
                signed = x - 2 ** width if x >= 2 ** (width - 1) else x
                self.assertEqual(Encoding.UNSIGNED.value_of(bits(x, width)), x)
                self.assertEqual(Encoding.TWOS_COMPLEMENT.value_of(bits(x, width)), signed)

    def test_unsigned_error_hides_signed_error(self):
        # 01111 vs 10000: 15 vs 16 unsigned, but 15 vs -16 signed
        exact, approx = bits(0b01111, 5), bits(0b10000, 5)
        self.assertEqual(abs(Encoding.UNSIGNED.value_of(exact) - Encoding.UNSIGNED.value_of(approx)), 1)
        self.assertEqual(abs(Encoding.TWOS_COMPLEMENT.value_of(exact) - Encoding.TWOS_COMPLEMENT.value_of(approx)), 31)

    def test_meta_file(self):
        self.assertEqual(read_encodings(SIGNED_ADDER)['r'], Encoding.TWOS_COMPLEMENT)
        self.assertEqual(read_encodings(ADDER)['r'], Encoding.UNSIGNED)


class TestPorts(unittest.TestCase):

    def labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'top.v')
            with open(path, 'w') as f:
                f.write(YOSYS_OUTPUT)
            return synthesize_verilog_to_notand_gate_level._rename_variables(path, path)

    def test_labels(self):
        self.assertEqual(self.labels(), {r'\a[0]': 'in0', r'\a[1]': 'in1', 's': 'in2', r'\r[0]': 'out0', r'\r[1]': 'out1'})

    def test_group_ports(self):
        (a, s, r) = group_ports(self.labels(), {'r': Encoding.TWOS_COMPLEMENT})
        self.assertEqual((a.name, a.bits, a.encoding), ('a', ('in0', 'in1'), Encoding.UNSIGNED))
        self.assertEqual((s.name, s.bits), ('s', ('in2',)))
        self.assertEqual((r.name, r.bits, r.encoding), ('r', ('out0', 'out1'), Encoding.TWOS_COMPLEMENT))

    def test_unknown_port_in_meta(self):
        with self.assertRaises(ValueError):
            group_ports(self.labels(), {'x': Encoding.TWOS_COMPLEMENT})


class TestOutputWeights(unittest.TestCase):

    A = Port('a', ('in0', 'in1'), Encoding.TWOS_COMPLEMENT)
    R = Port('r', ('out0', 'out1', 'out2'), Encoding.TWOS_COMPLEMENT)
    R_UNSIGNED = Port('r', ('out0', 'out1', 'out2'), Encoding.UNSIGNED)
    S = Port('s', ('out3',), Encoding.UNSIGNED)

    def test_unsigned_outputs_keep_the_old_behaviour(self):
        # signed inputs don't matter for the error, only the outputs do
        self.assertIsNone(output_weights((self.A, self.R_UNSIGNED, self.S), ('out0', 'out1', 'out2', 'out3')))

    def test_signed_output(self):
        self.assertEqual(output_weights((self.A, self.R), ('out0', 'out1', 'out2')), (1, 2, -4))

    def test_follows_the_order_of_the_graph(self):
        self.assertEqual(output_weights((self.A, self.R), ('out2', 'out0', 'out1')), (-4, 1, 2))

    def test_several_output_ports_must_be_unsigned(self):
        with self.assertRaises(NotImplementedError):
            output_weights((self.R, self.S), ('out0', 'out1', 'out2', 'out3'))


if __name__ == '__main__':
    unittest.main()
