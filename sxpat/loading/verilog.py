from typing import ClassVar, Dict, Iterable, List, Literal, Mapping, NamedTuple, Sequence, Tuple

import re
from textwrap import dedent

from sxpat.utils.filesystem import FS
from sxpat.utils.tools import require_tool
from os.path import join as path_join

from subprocess import run, PIPE, DEVNULL


__all__ = [
    'convert_verilog_to_notand_verilog',
    'convert_verilog_to_yosys_dot',
    'load_verilog_ports',
]


class convert_verilog_to_notand_verilog:
    """
    :authors: Morteza Rezaalipour, Marco Biasion
    """

    # TODO: this is DEPRECATED, but we will probably not be using this class anymore; but if so, update this (look at .aiger).
    _YOSYS_COMMAND: ClassVar = dedent(""" 
        read_verilog {input_path};
        synth -flatten -top top;
        opt;
        opt_clean -purge;
        abc -g NAND;
        opt;
        opt_clean -purge;
        splitnets -ports;
        opt;
        opt_clean -purge;
        write_verilog -noattr {output_path};
    """).replace('\n', ' ').strip()

    _MODULE_PATTERN: ClassVar = re.compile(r'^\s*module\s+\w+\s*\(([\w,\\\s\[\]]+?)\);', re.MULTILINE)
    _SPACES_PATTERN: ClassVar = re.compile(r'\s+')

    _INPUT_PATTERN: ClassVar = re.compile(r'^input (.+?)\s*$')
    _OUTPUT_PATTERN: ClassVar = re.compile(r'^output (.+?)\s*$')
    _RANGE_PATTERN: ClassVar = re.compile(r'\[(\d+):(\d+)\]')
    _VECTOR_PATTERN: ClassVar = re.compile(r'(?:\[\d+:\d+\]\s*)?(.*)')
    _PARTIAL_RELABEL_PATTERN: ClassVar = r'({key})([,;)\s]|$)'

    def __new__(cls, input_path: str, output_path: str):
        # prepare
        yosys_command = cls._YOSYS_COMMAND.format(input_path=input_path, output_path=output_path)

        # run command
        run(
            [require_tool('yosys')], input=yosys_command,
            stdout=DEVNULL, stderr=PIPE, text=True,
            check=True,
        )

        # post-processing
        cls._rename_variables(output_path, output_path)

    @classmethod
    def _rename_variables(cls, input_path: str, output_path: str):
        with open(input_path, 'r+') as _f:
            verilog = _f.read()
            lines = verilog.split(';')

        # EXTRACT PORT LIST
        # match the module signature (eg. module adder(a, b, c))
        match = cls._MODULE_PATTERN.search(verilog)
        if not match: raise RuntimeError(f'No signature was found in Verilog file `{input_path}`.')
        # extract port list (eg. [a, b, c])
        port_list = cls._SPACES_PATTERN.sub('', match.group(1)).split(',')

        # EXTRACT INPUTS/OUTPUTS
        input_dict, output_dict = cls._extract_inputs_outputs(lines, port_list)

        # RELABEL
        new_labels = cls._create_new_labels(port_list, input_dict, output_dict)
        lines = cls._relabel_variables(verilog.split('\n'), new_labels)

        FS.writefile(output_path, lines=(f'{l}\n' for l in lines), overwrite=True)

    @classmethod
    def _extract_inputs_outputs(cls, verilog_lines: List[str], port_list: Iterable[str]):
        # example input:
        #   module circuit(a, b, c, d)
        #   input [1:0] a;
        #   input [2:0]b;
        #   output d;
        #   output [3:0]c;
        # example output:
        #   input_dict = {0:(a, 2), 1:(b, 3)}
        #   output_dict = {3:(d, 1), 2:(c, 3)}

        ports = dict((p, i) for (i, p) in enumerate(port_list))
        input_dict: Dict[int, Tuple[str, int]] = dict()
        output_dict: Dict[int, Tuple[str, int]] = dict()

        for line in verilog_lines:
            line = line.strip()

            # extract inputs
            if match := cls._INPUT_PATTERN.search(line):
                # get all inputs on the line
                input_list = cls._SPACES_PATTERN.sub('', match.group(1)).split(',')
                input_list = cls._propagate_bitwidth(input_list)

                # store widths
                for inp in input_list:
                    name = cls._extract_name(inp)
                    if name not in ports:
                        raise RuntimeError(f'Input {name} is not in the port list.')

                    _index = ports[name]
                    input_dict[_index] = (name, cls._compute_width(inp))

            # extract outputs
            elif match := cls._OUTPUT_PATTERN.search(line):
                # get all outputs on the line
                output_list = cls._SPACES_PATTERN.sub('', match.group(1)).split(',')
                output_list = cls._propagate_bitwidth(output_list)

                # store widths
                for out in output_list:
                    name = cls._extract_name(out)
                    if name not in ports:
                        raise RuntimeError(f'Output {name} is not in the port list.')

                    _index = ports[name]
                    output_dict[_index] = (name, cls._compute_width(out))

        return (
            dict(sorted(input_dict.items())),
            dict(sorted(output_dict.items())),
        )

    @classmethod
    def _create_new_labels(
        cls,
        port_list: Sequence[str],
        input_dict: Mapping[int, Tuple[str, int]],
        output_dict: Mapping[int, Tuple[str, int]],
    ) -> Dict[str, str]:
        new_labels: Dict[str, str] = dict()

        for port_idx in input_dict:
            port = port_list[port_idx]
            if input_dict[port_idx][0] != port:
                raise RuntimeError(f'Input `{input_dict[port_idx][0]}` does not match port {port}')
            new_labels[port] = f'in{port_idx}'

        for (out_idx, port_idx) in enumerate(output_dict):
            port = port_list[port_idx]
            if output_dict[port_idx][0] != port:
                raise RuntimeError(f'Output `{input_dict[port_idx][0]}` does not match port {port}')
            new_labels[port_list[port_idx]] = f'out{out_idx}'

        return new_labels

    @classmethod
    def _relabel_variables(cls, verilog_lines: Iterable[str], labels: Mapping[str, str]) -> List[str]:
        """
            Relabel all variables with their new representation.

            :param verilog_lines: the lines to update
            :param labels: the mapping from old to new label
            :return: the updated list of lines
        """
        # copy
        verilog_lines = list(verilog_lines)

        # for all old/new pairs
        for (old, new) in labels.items():
            # compile the pattern
            pattern = re.compile(cls._PARTIAL_RELABEL_PATTERN.format(key=re.escape(old)))
            # update all lines
            for (i, line) in enumerate(verilog_lines):
                verilog_lines[i] = re.sub(pattern, lambda m: new + m.group(2), line)

        return verilog_lines

    @classmethod
    def _propagate_bitwidth(cls, inputs: Sequence[str]) -> List[str]:
        """
            Given a sequence of inputs, propagate the size of the first to the others.

            :param inputs: the raw sequence of inputs
            :return: the updated list of inputs

            Examples
            ---
            >>> propagate_bitwidth['[1:0]a', 'b']
            ['[1:0]a', '[1:0]b']
        """

        inputs = list(inputs)

        # if first is a vector, propagate its range to all others
        match = cls._RANGE_PATTERN.search(inputs[0])
        if match:
            vector_range = match.group(0)
            for i in range(1, len(inputs)):
                inputs[i] = vector_range + inputs[i]

        return inputs

    @classmethod
    def _extract_name(cls, variable: str) -> str:
        """
            Extract the name of the variable.

            :param variable: the raw string of the variable
            :return: the name of the variable
        """

        match = cls._VECTOR_PATTERN.search(variable)
        if match: return match.group(1)
        else: return variable

    @classmethod
    def _compute_width(cls, variable: str) -> int:
        """
            Compute the bit-width of the variable.

            :param variable: the raw string of the variable
            :return: the bit-width of the variable
        """

        match = cls._RANGE_PATTERN.search(variable)
        if match:
            _l_bound = int(match.group(1))
            _r_bound = int(match.group(2))
            return abs(_l_bound - _r_bound) + 1
        else:
            return 1


class convert_verilog_to_yosys_dot:
    """
    :authors: Morteza Rezaalipour, Marco Biasion
    """

    _YOSYS_COMMAND: ClassVar = dedent("""
        read_verilog {input_verilog_path};
        hierarchy -top top;
        opt;
        clean;
        show -prefix {output_dot_path} -format dot;
    """).replace('\n', ' ').strip()

    def __new__(cls, input_verilog_path: str, output_gv_path: str, temporary_path: str):
        # prepare
        tmp_dot_path = path_join(temporary_path, 'cvtgv_to_fd.dot')
        yosys_command = cls._YOSYS_COMMAND.format(input_verilog_path=input_verilog_path, output_dot_path=tmp_dot_path[:-4])

        # run command
        run(
            [require_tool('yosys'), '-QT'], input=yosys_command,
            stdout=DEVNULL, stderr=DEVNULL, text=True,
            check=True,
        )

        # move .dot to .gv
        FS.move(tmp_dot_path, output_gv_path, overwrite=True)


class load_verilog_ports:
    _PORTS_BLOCK_PATTERN: ClassVar = re.compile(r'-- START PORTS DATA --\s+(.*?)\s+-- END PORTS DATA --', re.S)
    _PORT_PATTERN: ClassVar = re.compile(r'(input|output) ([a-zA-Z0-9_$]+) (\d+)\s*')

    Port: ClassVar = NamedTuple('Port', [('type', Literal['input', 'output']), ('name', str), ('size', int)])

    _YOSYS_COMMAND: ClassVar = dedent('''
        read_verilog {input_verilog_path};
        hierarchy -top top;
        get_ports;
    ''')

    def __new__(cls, input_verilog_path: str) -> list[Port]:
        # prepare
        yosys_command = cls._YOSYS_COMMAND.format(input_verilog_path=input_verilog_path)

        # run command
        cproc = run(
            [require_tool('yosys'), '-QT', '-m.deps/objs/yosys/get_ports.so'],
            input=yosys_command,
            stdout=PIPE, stderr=DEVNULL, text=True,
            check=True,
        )

        # extract ports block
        out_m = cls._PORTS_BLOCK_PATTERN.search(cproc.stdout)
        if out_m is None: raise
        # parse ports
        ports = list[cls.Port]()
        for _p in out_m.group(1).splitlines():
            _m = cls._PORT_PATTERN.fullmatch(_p)
            if _m is None: raise RuntimeError()
            if _m[1] != 'input' and _m[1] != 'output': raise RuntimeError()
            ports.append(cls.Port(
                _m[1],  # always 'input' or 'output' # type: ignore
                _m[2],
                int(_m[3]),
            ))

        return ports
