from typing import Self
from typing import Literal, Optional, Union
import dataclasses as dc

import itertools
import functools as ft
import networkx as nx

from sxpat.graph.graph import PGraph, SGraph, IOGraph
from sxpat.graph.node import Extras, Node
from sxpat.error_iter import ErrorIterator
from sxpat.conf_explorer import ConfigurationExploration
from sxpat.newag import load_circuit_from_verilog
from sxpat.graph.canonical import canonical_hash, graphs_equal
from sxpat.converting.legacy import iograph_to_sgraph, iograph_with_weights
from sxpat.definitions.distances import *
from sxpat.subgraph_extractions.legacy import *

from sxpat.specifications import (
    Specifications, TemplateType, ErrorPartitioningType, SlashType, LabelingType, LabelingRelativeTo,
)

from sxpat.constants.misc import UNKNOWN, SAT

from sxpat.utils.filesystem import FS
from sxpat.utils.iterators import while_predicate
from sxpat.utils.names import extract_name
from sxpat.utils.timer import TimeRecorder, Timer2, DummyTimer
from sxpat.utils.print import pprint

from sxpat.metrics import MetricsEstimator

from sxpat.definitions.templates import get_specialized as get_templater

from sxpat.definitions.questions import exists_parameters
from sxpat.definitions.questions.max_distance_evaluation import MaxDistanceEvaluation

from sxpat.subgraph_extractions.manual import extract

from sxpat.solvers import get_specialized as get_solver
from sxpat.solvers import Z3DirectBitVecSolver

from sxpat.converting import set_bool_constants, prevent_assignment
from sxpat.converting import VerilogExporter

from sxpat.labelling.labelling import Labelling

from sxpat.fast_labeling import (
    SamplingLabeler, fast_labeling, label_with_patterns, upper_bound, lower_bound,
)
from sxpat.labelling import patterns as labeling_patterns
from sxpat.slash_inputs import remove_inputs


def explore_grid(specs_obj: Specifications):
    # initial setup
    # store circuits
    FS.copy(specs_obj.exact_benchmark, tmp := FS.joinpath(specs_obj.path.run.verilog, 'origin.v'))
    specs_obj.exact_benchmark = tmp
    FS.copy(specs_obj.current_benchmark, tmp := FS.joinpath(specs_obj.path.run.verilog, 'current.v'))
    specs_obj.current_benchmark = tmp
    # load exact circuit and compute its metrics
    exact_graph = load_circuit_from_verilog(specs_obj.exact_benchmark, specs_obj.path.run)
    exact_circuit_metrics = MetricsEstimator.estimate_metrics(
        specs_obj.path.synthesis, specs_obj.exact_benchmark, specs_obj.path.run.temporary)

    #
    all_generated_circuits_data = [
        CircuitData(
            'origin.v',
            FS.joinpath(specs_obj.path.run.verilog, f'origin.v'),
            exact_circuit_metrics.area,
            exact_circuit_metrics.power,
            exact_circuit_metrics.delay,
            0,
            0
        )
    ]
    specs_obj.details_storage.add(
        origin_circuit_area=exact_circuit_metrics.area,
        origin_circuit_power=exact_circuit_metrics.power,
        origin_circuit_delay=exact_circuit_metrics.delay,
    )

    #
    previous_graphs: list[SGraph] = list()
    obtained_wce_exact = 0
    specs_obj.iteration = 0

    # initialize error iterator (error partitioning)
    erriter = error_iterator_factory(specs_obj)
    if erriter is None:
        specs_obj.stats_storage.stage(ERROR='illegal_state__error_partitioning').commit()
        raise NotImplementedError('invalid error iteration')

    # do the preliminary input-slash if required
    if specs_obj.slash is SlashType.SLASH_INPUT_ITERATIVE:
        # slash of inputs (iterative): a one-shot transformation of the exact benchmark,
        # applied before the exploration loop so that it does not consume an error partition
        slash_circuit_data = do_slash_input_iterative(specs_obj)

        #
        all_generated_circuits_data.append(slash_circuit_data)
        specs_obj.stats_storage.commit()
        # print the slashed circuit metrics in the same format as the iterations
        print_current_model([slash_circuit_data], origin_circuit_data=exact_circuit_metrics)

    # fixpoint cycle detection: canonical hash of every model produced at a given et
    seen_models = []
    #
    for (
        specs_obj.iteration,
        specs_obj.et,
        *_,
    ) in zip(
        itertools.count(1),  # iteration id
        erriter,  # error threshold for the iteration
        # fixpoint partitioning has no error ladder to walk: the loop runs until an extraction
        # reproduces the previous circuit, so the `max_error` stop would end it far too early
        while_predicate(lambda: specs_obj.error_partitioning == ErrorPartitioningType.FIXPOINT
                        or obtained_wce_exact < specs_obj.max_error),  # normal continuation
    ):
        # circuit-slash pass
        if specs_obj.slash is SlashType.SLASH_SUBGRAPH:
            # first iteration: apply slash
            if specs_obj.iteration == 1:
                # store relevant specifications values
                preserved_slash_state = (specs_obj.labeling, specs_obj.extraction_mode)

                # update specifications
                specs_obj.labeling = LabelingType.MAX
                specs_obj.extraction_mode = 100
                specs_obj.et = specs_obj.error_for_slash

            # second iteration: restore state
            elif specs_obj.iteration == 2:
                (specs_obj.labeling, specs_obj.extraction_mode) = preserved_slash_state

            # skip all iterations implicitly achieved through the slash to kill step
            if specs_obj.iteration > 1 and specs_obj.et < specs_obj.error_for_slash:
                specs_obj.stats_storage.ignore()
                continue

        # logging
        specs_obj.stats_storage.stage(
            iteration=specs_obj.iteration,
            error_threshold=specs_obj.et,
            circuit_to_approximate=FS.relpath(specs_obj.current_benchmark, specs_obj.path.run.base_folder),
        )
        pprint.info1(f'benchmark {specs_obj.current_benchmark}')
        pprint.info1(f'iteration {specs_obj.iteration} with et {specs_obj.et}, available error {specs_obj.max_error}'
                     if specs_obj.subxpat else
                     f'Only one iteration with et {specs_obj.et}')

        # > grid step settings

        # import the graph
        with Timer2.default() as _timer:
            current_graph = load_circuit_from_verilog(specs_obj.current_benchmark, specs_obj.path.run)
        # logging
        specs_obj.stats_storage.stage(annotated_graphs_initialization_time=_timer.total())
        print(f'annotated_graph_loading_time = {_timer.total()}')

        # label graph
        if specs_obj.requires_labeling:
            print('started labelling')

            with Timer2.default() as _timer:
                weights = label_graph(exact_graph, current_graph, specs_obj)
                for (i, n) in enumerate(current_graph.outputs_names):
                    # previous-relative: 2**i by construction; origin-relative: the labelled value
                    weights[n] = (specs_obj.outputs_weights or {}).get(n, 2 ** i)
                current_graph = iograph_with_weights(current_graph, weights)

            # logging
            specs_obj.stats_storage.stage(labelling_time=_timer.total())
            print(f'labelling_time = {_timer.total()}')

        # extract subgraph
        with Timer2.default() as _timer:
            subgraph_nodes = extract_subgraph(current_graph, specs_obj)
            subgraph_is_available = len(subgraph_nodes) > 0
            current_graph = iograph_to_sgraph(current_graph, subgraph_nodes)
        previous_graphs.append(current_graph)
        # logging
        specs_obj.stats_storage.stage(
            subgraph_extraction_time=_timer.total(),
            subgraph_nodes_count=len(current_graph.subgraph_nodes),
            subgraph_inputs_count=len(current_graph.subgraph_inputs),
            subgraph_outputs_count=len(current_graph.subgraph_outputs),
        )
        print(f'subgraph_extraction_time = {_timer.total()}')
        # debug logging
        if specs_obj.debug:
            from sxpat.newag import export_annotated_graph
            # construct path
            _path = FS.joinpath(specs_obj.path.run.graphviz, f'{extract_name(specs_obj.current_benchmark)}_subgraph.gv')
            _p_path = FS.relpath(_path, specs_obj.path.run.base_folder)
            # export graph
            export_annotated_graph(current_graph, _path)
            specs_obj.stats_storage.stage(subgraph_dot=_p_path)
            print(f'subgraph exported at {_path}')

        # guard: skip if no subgraph was found
        if not subgraph_is_available:
            erriter.give_feedback(error_to_previous=0)
            # logging
            pprint.warning(f'No subgraph available.')
            specs_obj.stats_storage.commit()
            # with `et` pinned there is nothing left to partition: no subgraph means no further
            # approximation is possible, so stop instead of re-asking the same question (measured:
            # 198 empty iterations before the iterator's safety cap)
            if specs_obj.error_partitioning == ErrorPartitioningType.FIXPOINT:
                pprint.warning('Fixpoint partitioning: nothing left to approximate.')
                break
            continue

        # fixpoint partitioning: `et` never moves, so an extraction that reproduces the previous
        # circuit is the end of the run (not a skipped iteration)
        if (
            specs_obj.error_partitioning == ErrorPartitioningType.FIXPOINT
            and len(previous_graphs) >= 2
            and are_circuits_equal(previous_graphs[-2], previous_graphs[-1])
        ):
            pprint.warning('The subgraph is equal to the previous one: fixpoint reached.')
            specs_obj.stats_storage.commit()
            break

        # guard: skip if the subraph is equal to the previous one
        # note:  does not apply for extraction mode 6 and 0
        if (
            specs_obj.extraction_mode != 6 and specs_obj.extraction_mode != 0
            and len(previous_graphs) >= 2
            and are_circuits_equal(previous_graphs[-2], previous_graphs[-1])
        ):
            erriter.give_feedback(error_to_previous=0)
            # logging
            pprint.warning('The subgraph is equal to the previous one. Skipping iteration ...')
            specs_obj.stats_storage.commit()
            continue

        # explore the grid
        pprint.info2(f'Grid ({specs_obj.grid_param_1} X {specs_obj.grid_param_2}) and et={specs_obj.et} exploration started...')
        confexplorer = configuration_explorer_factory(
            specs_obj,
            len(current_graph.subgraph_inputs),
            len(current_graph.subgraph_outputs),
        )
        if confexplorer is None:
            specs_obj.stats_storage.stage(ERROR='illegal_state__configuration_exploration').commit()
            raise NotImplementedError('invalid error iteration')

        found_approximations: list[IOGraph] = []
        for conf in confexplorer:
            # TODO: will be removed on a complete generalisation of the exploration
            lpp, ppo = conf

            timer_cell = Timer2.default().start()
            print(f'Cell({conf}) at iteration {specs_obj.iteration}: ', end='')

            # > cell step settings

            # update the context
            update_context(specs_obj, lpp, ppo)
            # logging
            specs_obj.stats_storage.stage(
                cell_coord_0=lpp,
                cell_coord_1=ppo,
            )

            # define template (and relative constraints)
            with Timer2.default() as _timer_define:
                param_circ: PGraph
                param_circ, *param_circ_constr = get_templater(specs_obj).define(current_graph, specs_obj)  # pyright: ignore[reportAssignmentType]
            # define question
            with _timer_define:
                base_question = exists_parameters.not_above_threshold_forall_inputs(
                    current_graph, param_circ,
                    AbsoluteDifferenceOfInteger, specs_obj.et,
                )
            # logging
            specs_obj.stats_storage.stage(grid_phase_definition_time=_timer_define.total())

            # prepare solver/question
            _timer_solve = Timer2.default()
            solve = get_solver(specs_obj).solve
            question = [exact_graph, param_circ, *param_circ_constr, *base_question]
            #
            models = []
            status = UNKNOWN
            for i in range(specs_obj.wanted_models):
                specs_obj.sub_iteration = f'ca{lpp}_cb{ppo}_m{i}'

                # prevent parameters combination if any
                if len(models) > 0: question.append(prevent_assignment(models[-1], i - 1))

                # solve question
                with _timer_solve:
                    status, model = solve(question, specs_obj)

                # terminate if status is not sat, otherwise store the model
                if status != SAT: break
                models.append(model)
            #
            if len(models) > 0: status = SAT
            # logging
            timer_cell.stop()
            specs_obj.stats_storage.stage(
                grid_phase_solution_time=_timer_solve.total(),
                status=status.upper(),
                cell_time=timer_cell.total(),
            )

            # update exploration
            confexplorer.give_result(conf, status)

            # skip if no model found
            if status != SAT:
                # logging
                pprint.warning(status.upper(), f'{timer_cell.total():.2f}s')
                specs_obj.stats_storage.commit()

            # otherwise verify all models and select best for next iteration
            else:
                pprint.success(f'{status.upper()} ({len(models)} models found)', f'{timer_cell.total():.2f}s')

                # store approximation
                found_approximations.extend(
                    set_bool_constants(param_circ, model, skip_missing=True)
                    for model in models
                )
                # a circuit was found, stop grid exploration
                break

        if len(found_approximations) > 0:
            # synthesise all found approximations
            _synth_approximations = tuple(
                synthesize_approximation(approx_circuit, specs_obj, model_number)
                for model_number, approx_circuit in enumerate(found_approximations)
            )

            # verify all approximations and store errors
            pprint.info1('verifying all approximate circuits ...')
            _timer_verification = Timer2.default()
            verified_approximations: list[CircuitData] = []
            # for candidate_path, candidate_data in cur_model_results.items():
            for candidate_data in _synth_approximations:
                #
                with Timer2.default() as _timer:
                    cur_graph = load_circuit_from_verilog(candidate_data.path, specs_obj.path.run)
                # logging
                specs_obj.stats_storage.stage(erroreval_annotated_graphs_initialization_time=_timer.total())
                print(f'erreval_annotated_graph_loading_time = {_timer.total()}')

                # compute errors relative to origin and previous
                with _timer_verification:
                    errors = CircuitRelativeErrors(
                        error_evaluation(exact_graph, cur_graph, specs_obj),
                        error_evaluation(current_graph, cur_graph, specs_obj),
                    )

                #
                if errors.error_to_origin > specs_obj.et:
                    # logging
                    specs_obj.stats_storage.stage(
                        verification_time=_timer_verification.total(),
                        ERROR='error_verification_failed',
                    )
                    specs_obj.stats_storage.commit()
                    #
                    raise Exception(
                        f'ErrorEval Verification FAILED with wce = {errors.error_to_origin}'
                        f' for circuit {candidate_data.path}'
                    )

                verified_approximations.append(CircuitData.combine(candidate_data, errors))

            # logging
            specs_obj.stats_storage.stage(verification_time=_timer_verification.total())

            # sort circuits and select best
            sorted_circuits = sorted(verified_approximations, key=ft.cmp_to_key(model_compare))
            best_model_data = sorted_circuits[0]
            pprint.success(f'ErrorEval verification PASSED. ( wce = {best_model_data.error_to_origin} )')

            # store all circuits
            all_generated_circuits_data.extend(sorted_circuits)

            # fixpoint: stop once this exact model has already been produced at this error
            # threshold; the hash is canonical, and the equality is re-checked on a hit
            if specs_obj.error_partitioning == ErrorPartitioningType.FIXPOINT:
                next_graph = load_circuit_from_verilog(best_model_data.path, specs_obj.path.run)
                next_hash = canonical_hash(next_graph)
                repeated = any(
                    seen_et == specs_obj.et and seen_hash == next_hash
                    and graphs_equal(seen_graph, next_graph)
                    for (seen_et, seen_hash, seen_graph) in seen_models
                )
                seen_models.append((specs_obj.et, next_hash, next_graph))
                if repeated:
                    pprint.i1(f'Fixpoint reached: model already seen at et={specs_obj.et}, stopping.')
                    break

            # prepare for next iteration
            specs_obj.current_benchmark = best_model_data.path
            obtained_wce_exact: int = best_model_data.error_to_origin
            erriter.give_feedback(
                error_to_origin=best_model_data.error_to_origin,
                error_to_previous=best_model_data.error_to_previous,
            )

            # logging
            # commit all circuit data
            for (i, circuit_data) in enumerate(sorted_circuits):
                specs_obj.stats_storage.stage(
                    circuit_path=FS.relpath(circuit_data.path, specs_obj.path.run.base_folder),
                    circuit_error=circuit_data.error_to_origin,
                    circuit_area=circuit_data.area,
                    circuit_power=circuit_data.power,
                    circuit_delay=circuit_data.delay,
                    circuit_is_best=(i == 0),
                )
                specs_obj.stats_storage.commit()
            # print table
            print_current_model(sorted_circuits, origin_circuit_data=exact_circuit_metrics)

            # zero area found
            if best_model_data.area == 0:
                pprint.info3('Area zero found!\nTerminating.')
                break

        else:
            # prepare for next iteration
            erriter.give_feedback(error_to_previous=0)
            if specs_obj.error_partitioning == ErrorPartitioningType.FIXPOINT:
                pprint.i1('Fixpoint partitioning: the exploration found no approximation, stopping.')
                break

        # debug
        if specs_obj.debug: specs_obj.stats_storage.flush()

    # find best circuit between all the generated ones for each order of metric
    return ResultCircuitsSelection(
        area_power_delay=min(all_generated_circuits_data, key=lambda d: (d.area, d.power, d.delay, d.error_to_origin)),
        area_delay_power=min(all_generated_circuits_data, key=lambda d: (d.area, d.delay, d.power, d.error_to_origin)),
        power_area_delay=min(all_generated_circuits_data, key=lambda d: (d.power, d.area, d.delay, d.error_to_origin)),
        power_delay_area=min(all_generated_circuits_data, key=lambda d: (d.power, d.delay, d.area, d.error_to_origin)),
        delay_area_power=min(all_generated_circuits_data, key=lambda d: (d.delay, d.area, d.power, d.error_to_origin)),
        delay_power_area=min(all_generated_circuits_data, key=lambda d: (d.delay, d.power, d.area, d.error_to_origin)),
    )


def synthesize_approximation(
    approximate_circuit: IOGraph,
    specs: Specifications,
    approx_id: int = 0,
    metrics_timer: TimeRecorder = DummyTimer(),
) -> CircuitSynthesisData:
    # export approximate graph as verilog
    circuit_id = f'gen_iter{specs.iteration}_model{approx_id}'
    verilog_path = FS.joinpath(specs.path.run.verilog, f'{circuit_id}.v')
    VerilogExporter.to_file(
        approximate_circuit, verilog_path,
        VerilogExporter.Info(model_number=approx_id),
    )

    # compute circuit metrics
    with metrics_timer:
        _metrics = MetricsEstimator.estimate_metrics(
            specs.path.synthesis, verilog_path,
            specs.path.run.temporary,
        )
    return CircuitSynthesisData(
        circuit_id, verilog_path,
        _metrics.area, _metrics.power, _metrics.delay,
    )


def error_evaluation(reference_circuit: IOGraph, current_circuit: IOGraph, specs_obj: Specifications) -> int:
    # define error evaluation question
    p_graph, c_graph = MaxDistanceEvaluation.define(current_circuit)
    # solve error evaluation question
    status, model = Z3DirectBitVecSolver.solve((reference_circuit, p_graph, c_graph), specs_obj)

    #
    assert status == SAT
    assert len(model) == 1

    # return the only value (the absolute distance between the two circuits)
    return next(iter(model.values()))


def update_context(specs_obj: Specifications, lpp: int, ppo: int):
    specs_obj.lpp = lpp
    specs_obj.ppo = specs_obj.pit = ppo


def print_current_model(
        sorted_models_data: list[CircuitData],
        origin_circuit_data: Optional[MetricsEstimator.Metrics] = None,
        normalize: bool = False
) -> None:
    # imports
    from tabulate import tabulate

    #
    data = list()

    # if the exact is given, print that too
    if origin_circuit_data is not None:
        # add exact circuit data
        origin_area, origin_power, origin_delay = (
            origin_circuit_data.area, origin_circuit_data.power, origin_circuit_data.delay)
        data.append(['Exact', origin_area, origin_power, origin_delay, 0])

        # if the models data should be normalized to the exact, normalize into a copy
        if normalize:
            sorted_models_data = [
                CircuitData(
                    '',
                    model_data.path,
                    model_data.area / origin_area,
                    model_data.power / origin_power,
                    model_data.delay / origin_delay,
                    model_data.error_to_origin,
                    model_data.error_to_previous,
                )
                for model_data in sorted_models_data
            ]

    # aggregate table data
    data.extend(
        (
            model_data.id,
            model_data.area, model_data.power, model_data.delay,
            model_data.error_to_origin
        )
        for model_data in sorted_models_data
    )
    # print table
    pprint.success(tabulate(data, headers=['Design ID', 'Area', 'Power', 'Delay', 'Error']))


def extract_subgraph(circuit: IOGraph, specs_obj: Specifications) -> list[str]:
    if specs_obj.subxpat:
        return {
            0: find_subgraph_output_nodes_ascendant,
            1: find_subgraph,
            2: find_subgraph_sensitivity,
            3: find_subgraph_sensitivity_no_io_constraints,
            4: find_subgraph_feasible,
            42: extract,
            5: find_subgraph_feasible_hard,
            55: find_subgraph_feasible_hard_datatype_bitvec,
            6: find_subgraph_feasible_hard_datatype_bitvec_mintreshold,
            100: slash_to_kill,
            11: find_subgraph_feasible_soft,
            12: find_subgraph_feasible_soft_outputs,
        }[specs_obj.extraction_mode](circuit, specs_obj)
    else:  # monolithic XPAT
        return [n.name for n in circuit.inners]


def do_slash_input_iterative(specs: Specifications):
    """
    :authors: Lorenzo Spada
    """

    # remove the inputs that can be tied to a shared constant while keeping
    # the resulting circuit within `error_for_slash` of the original one
    specs.sub_iteration = 'slash'
    with Timer2.default() as _timer:
        specs.current_benchmark, slash_error = remove_inputs(specs)
    slash_time = _timer.total()

    # the pass may produce a circuit whose error exceeds the global budget
    if slash_error > specs.max_error:
        pprint.warning(
            f'the slash pass produced a circuit with error {slash_error}, which exceeds the '
            f'maximum error ({specs.max_error}): the resulting circuit may not satisfy the constraints'
        )

    slash_metrics = MetricsEstimator.estimate_metrics(
        specs.path.synthesis, specs.current_benchmark, specs.path.run.temporary,
    )

    slash_circuit_data = CircuitData(
        'gen_slash',
        specs.current_benchmark,
        slash_metrics.area,
        slash_metrics.power,
        slash_metrics.delay,
        slash_error,
        slash_error,
    )

    # logging (iteration 0: the pass runs before the exploration loop)
    specs.stats_storage.stage(
        iteration=specs.iteration,
        slash_error=slash_error,
        slash_area=slash_metrics.area,
        slash_power=slash_metrics.power,
        slash_delay=slash_metrics.delay,
        slash_time=slash_time,
    )

    return slash_circuit_data


def error_iterator_factory(
    specs: Specifications,
) -> ErrorIterator | None:
    import sxpat.error_iter as _ei

    if specs.subxpat:
        match specs.error_partitioning:
            case ErrorPartitioningType.ASCENDING:
                return _ei.AscendingEI(specs.max_error, 2)
            case ErrorPartitioningType.SMART_ASCENDING:
                return _ei.SmartAscendingEI(specs.max_error, 2)
            case ErrorPartitioningType.DESCENDING:
                return _ei.DescendingEI(specs.max_error)
            case ErrorPartitioningType.SMART_DESCENDING:
                return _ei.SmartDescendingEI(specs.max_error)
            case ErrorPartitioningType.FIXPOINT:
                return _ei.FixpointEI(specs.max_error)
            case _:
                return None
    else:
        return _ei.XPATEI(specs.max_error)


def configuration_explorer_factory(
    specs: Specifications,
    subgraph_inputs_count: int,
    subgraph_outputs_count: int,
) -> ConfigurationExploration | None:
    import sxpat.conf_explorer as _cf

    match specs.template:
        case TemplateType.NON_SHARED:
            return _cf.NonShared_Exploration(specs.max_lpp, specs.max_ppo, subgraph_inputs_count)
        case TemplateType.SHARED:
            return _cf.Shared_Exploration(specs.max_pit, subgraph_outputs_count)
        case _:
            return None


def label_graph(exact: IOGraph, current: IOGraph, specs_obj: Specifications) -> dict[str, int]:
    """Compute the weight of every relevant node of the `current` circuit."""

    # the labelling pass runs before the grid exploration, which is what normally
    # sets `sub_iteration` (it names the scripts of the exact labelling queries)
    specs_obj.sub_iteration = 'labelling'

    relative_to_origin = specs_obj.labeling_relative_to == LabelingRelativeTo.ORIGIN
    reference = exact if relative_to_origin else current
    to_be_labelled: IOGraph = current

    # level 100 is "no solving at all": the column's own simple mode. The sampling types keep
    # their own meaning (sampled labels), which is also a no-solving mode, so they fall through to
    # the engine with every pattern rule off.
    # --labeling-level=100 selects no rule at all, which is exactly what simple_min/simple_max
    # compute, so the two spellings are normalised onto one path: they must not disagree, and in
    # particular they must share the output-weight treatment below.
    labeling = specs_obj.labeling
    if specs_obj.labeling_level == 100 and labeling in (LabelingType.MIN, LabelingType.MAX):
        labeling = LabelingType.SIMPLE_MIN if labeling == LabelingType.MIN else LabelingType.SIMPLE_MAX
    simple = labeling in (LabelingType.SIMPLE_MIN, LabelingType.SIMPLE_MAX)

    def engine_config():
        column = 'min' if specs_obj.labeling in (LabelingType.MIN, LabelingType.SAMPLE_MIN) else 'max'
        reference = 'origin' if relative_to_origin else 'current'
        config = labeling_patterns.config_for_level(specs_obj.labeling_level, column, reference)
        if specs_obj.labeling_rules:
            config = config.with_overrides(**specs_obj.labeling_rules)
        # the two manual knobs for the prune: on/off regardless of the level, and its multiplier
        if specs_obj.labeling_prune == 'off':
            config = dc.replace(config, prune=0)
        elif specs_obj.labeling_prune == 'always' and not config.prune:
            config = dc.replace(config, prune=1)
        if specs_obj.labeling_prune_k is not None and config.prune:
            config = dc.replace(config, prune=specs_obj.labeling_prune_k)
        return config

    if labeling == LabelingType.SIMPLE_MIN:
        weights = lower_bound(current)
    elif labeling == LabelingType.SIMPLE_MAX:
        weights = upper_bound(current)
    elif specs_obj.labeling in (LabelingType.SAMPLE_MIN, LabelingType.SAMPLE_MAX):
        sampler = SamplingLabeler(
            reference, current,
            n_samples=specs_obj.labeling_samples,
            seed=specs_obj.labeling_seed,
            minimise=specs_obj.labeling == LabelingType.SAMPLE_MIN,
        )
        weights = (
            label_with_patterns(exact, current, specs_obj.et, specs_obj, engine_config(),
                                sampler=sampler, skip_at_output=not relative_to_origin)
            if specs_obj.labeling_level
            else fast_labeling(
                exact, current, specs_obj.et, specs_obj,
                skip_at_output=not relative_to_origin,
                sampler=sampler,
            )
        )
    else:
        # the exact modes use the same solver at every iteration: the one selected
        # by the specifications (a separate engine for the first iteration only would
        # make the weights depend on the iteration rather than on the circuit)
        labeller = Labelling(
            reference, to_be_labelled,
            specs_obj,
            minimise=specs_obj.labeling == LabelingType.MIN,
            use_functions=True,
        )
        weights = (
            label_with_patterns(exact, current, specs_obj.et, specs_obj, engine_config(),
                                labeller=labeller, skip_at_output=not relative_to_origin)
            if specs_obj.labeling_level
            else fast_labeling(
                exact, current, specs_obj.et, specs_obj,
                skip_at_output=not relative_to_origin,
                labeller=labeller,
            )
        )

    # relative to the origin an output's error is not `2**i`: the deviation already present in the
    # current circuit is part of it, so it has to be labelled like any other node (a single NOT on
    # the output's own driver). The previous-relative column keeps the closed form.
    # an output's weight is its FREE label (its driver ignored), like every other node's
    if simple and relative_to_origin:
        free_outputs = Labelling(
            reference, to_be_labelled, specs_obj,
            minimise=specs_obj.labeling in (LabelingType.MIN, LabelingType.SAMPLE_MIN),
            use_functions=True, fault=Labelling.FREE_OUTPUT_FAULT,
        )
        specs_obj.outputs_weights = {name: free_outputs.label_node(name)
                                     for name in to_be_labelled.outputs_names}

    return weights


def are_circuits_equal(g1: SGraph, g2: SGraph) -> bool:
    class _Node(Node, Extras): ...

    def node_matcher(_n1: dict, _n2: dict) -> bool:
        n1: _Node = _n1[SGraph.K]
        n2: _Node = _n2[SGraph.K]
        return (
            type(n1) == type(n2)
            and n1.in_subgraph == n2.in_subgraph
        )

    return nx.is_isomorphic(g1._inner, g2._inner, node_match=node_matcher)


@dc.dataclass(frozen=True)
class CircuitSynthesisData:
    id: str
    path: str
    area: float
    power: float
    delay: float


@dc.dataclass(frozen=True)
class CircuitRelativeErrors:
    error_to_origin: int
    error_to_previous: int


@dc.dataclass(frozen=True, slots=True)
class CircuitData(CircuitRelativeErrors, CircuitSynthesisData):
    @classmethod
    def combine(cls, cd1: CircuitSynthesisData, er: CircuitRelativeErrors) -> Self:
        return cls(**dc.asdict(cd1), **dc.asdict(er))


@dc.dataclass(frozen=True)
class ResultCircuitsSelection:
    area_power_delay: CircuitData
    area_delay_power: CircuitData
    power_area_delay: CircuitData
    power_delay_area: CircuitData
    delay_area_power: CircuitData
    delay_power_area: CircuitData

    @property
    def apd(self): return self.area_power_delay
    @property
    def adp(self): return self.area_delay_power
    @property
    def pad(self): return self.power_area_delay
    @property
    def pda(self): return self.power_delay_area
    @property
    def dap(self): return self.delay_area_power
    @property
    def dpa(self): return self.delay_power_area


def print_results(sel: ResultCircuitsSelection):
    from tabulate import tabulate
    print(tabulate(
        headers=['metrics', 'file', 'area', 'power', 'delay', 'error'],
        tabular_data=[
            ['area->power->delay', sel.apd.path, sel.apd.area, sel.apd.power, sel.apd.delay, sel.apd.error_to_origin],
            ['area->delay->power', sel.adp.path, sel.adp.area, sel.adp.power, sel.adp.delay, sel.adp.error_to_origin],
            ['power->area->delay', sel.pad.path, sel.pad.area, sel.pad.power, sel.pad.delay, sel.pad.error_to_origin],
            ['power->delay->area', sel.pda.path, sel.pda.area, sel.pda.power, sel.pda.delay, sel.pda.error_to_origin],
            ['delay->area->power', sel.dap.path, sel.dap.area, sel.dap.power, sel.dap.delay, sel.dap.error_to_origin],
            ['delay->power->area', sel.dpa.path, sel.dpa.area, sel.dpa.power, sel.dpa.delay, sel.dpa.error_to_origin],
        ],
        tablefmt='simple_outline',
    ))


def model_compare(a: CircuitData, b: CircuitData) -> Union[Literal[-1], Literal[0], Literal[+1]]:
    if a.area < b.area: return -1
    elif a.area > b.area: return +1
    elif a.error_to_origin < b.error_to_origin: return -1
    elif a.error_to_origin > b.error_to_origin: return +1
    else: return 0
