from textwrap import dedent
from typing import ClassVar, NamedTuple

import re
import functools as ft
import subprocess

from sxpat.utils.filesystem import FS
from sxpat.utils.names import extract_name
from sxpat.utils.tools import require_tool

from sxpat.specifications import Paths


__all__ = ['MetricsEstimator']


class MetricsEstimator:
    """
    :authors: Marco Biasion
    """

    _MODULE_NAME_PATTERN: ClassVar = re.compile(r'module\s+([a-zA-Z0-9_$]+)\s*\(')

    _AREA_ANY_PATTERN: ClassVar = re.compile(r'Chip area for module .*?: (\S+)$', re.M)
    _AREA_ZERO_PATTERN: ClassVar = re.compile(r'Don\'t call ABC as there is nothing to map')
    _DELAY_PATTERN: ClassVar = re.compile(r'^\s+(\S+)\s+data arrival time\n\n', re.M)
    _POWER_PATTERN: ClassVar = re.compile(r'^Total\s+\S+\s+\S+\s+\S+\s+(\S+)\s+', re.M)

    YOSYS_BASE_COMMAND: ClassVar = dedent("""
        read_verilog "{verilog_path}";
        synth -flatten;
        opt_clean -purge;
        abc -liberty {lib_path} -script {abc_script_path};
        stat -liberty {lib_path};
        write_verilog -noattr "{metrics_verilog_path}";
    """).strip()
    STA_BASE_COMMAND: ClassVar = dedent("""
        read_liberty "{lib_path}";
        read_verilog "{metrics_verilog_path}";
        link_design "{module_name}";
        create_clock -name clk -period 1;
        set_input_delay -clock clk 0 [all_inputs];
        set_output_delay -clock clk 0 [all_outputs];
        report_checks -digits 12;
        report_power -digits 12;
        exit;
    """).strip()

    Metrics: ClassVar = NamedTuple('Metrics', [('area', float), ('power', float), ('delay', float)])

    __slots__ = ('_syn_paths', '_temporary_folder', 'cached', '__call__')

    def __init__(
        self,
        syn_paths: Paths.Synthesis,
        temporary_folder: str,
    ):
        self._syn_paths = syn_paths
        self._temporary_folder = temporary_folder

        # define access
        self.__call__ = self._estimate
        self.cached = ft.cache(self._estimate)

    def _estimate(
        self,
        in_verilog_path: str,
    ) -> Metrics:
        """
        Sythesise a circuit and estimate its metrics.
        """

        # compute names and paths
        circuit_name = extract_name(in_verilog_path)
        out_optmet_verilog_path = FS.joinpath(self._temporary_folder, f'{circuit_name}_for_metrics.v')
        module_name = self._extract_module_name(in_verilog_path)

        # optimise circuit and extract area
        area = self.optimise_circuit(self._syn_paths, in_verilog_path, out_optmet_verilog_path)

        # define sta command to get delay and power
        sta_command = self.STA_BASE_COMMAND.format(
            # circuit
            metrics_verilog_path=out_optmet_verilog_path,
            module_name=module_name,
            # config
            lib_path=self._syn_paths.cell_library,
        )
        # run script
        sta_result = subprocess.run(
            [require_tool('sta')], input=sta_command,
            capture_output=True, text=True,
            check=True,
        )
        if 'Error: cannot read file ' in sta_result.stderr:  # patch for opensta 2.0.17 (higher versions return 1 on failure)
            raise subprocess.CalledProcessError(sta_result.returncode, sta_result.args,
                                                output=sta_result.stdout, stderr=sta_result.stderr)

        # parse power
        if (m := self._POWER_PATTERN.search(sta_result.stdout)) is not None:
            power = float(m.group(1))
        else:
            power = 0.0
        # parse delay
        if (m := self._DELAY_PATTERN.search(sta_result.stdout)) is not None:
            delay = float(m.group(1))
        else:
            delay = 0.0

        return self.Metrics(area, power, delay)

    @classmethod
    def _extract_module_name(
        cls,
        verilog_path: str,
    ) -> str:
        verilog_str = FS.readfile(verilog_path)

        if m := cls._MODULE_NAME_PATTERN.search(verilog_str): return m.group(1)
        else: raise RuntimeError(f'No module name found in {verilog_path}')

    @classmethod
    def optimise_circuit(
        cls,
        syn_paths: Paths.Synthesis,
        in_verilog_path: str,
        out_optmet_verilog_path: str,
    ) -> float:
        """
        Optimise the given circuit for the wanted cell library, and save it at the given path.
        Returns the area of the optimised circuit.
        """

        # prepare yosys command to get area and to generate optimised verilog
        yosys_command = cls.YOSYS_BASE_COMMAND.format(
            # circuit
            verilog_path=in_verilog_path,
            metrics_verilog_path=out_optmet_verilog_path,
            # config
            lib_path=syn_paths.cell_library,
            abc_script_path=syn_paths.abc_script,
        )
        # run script
        yosys_result = subprocess.run(
            [require_tool('yosys')], input=yosys_command,
            capture_output=True, text=True,
            check=True,
        )
        # parse resulting area
        if (m := cls._AREA_ANY_PATTERN.search(yosys_result.stdout)) is not None:
            return float(m.group(1))
        elif (m := cls._AREA_ZERO_PATTERN.search(yosys_result.stdout)) is not None:
            return 0.0
        else:
            raise Exception('Yosys ERROR!\nNo useful information in the stats log!')
