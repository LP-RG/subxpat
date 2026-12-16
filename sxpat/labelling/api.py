"""The labelling entry point: pick the reference, resolve the mode and dispatch to a backend."""

from __future__ import annotations

import dataclasses as dc
from typing import Dict

from sxpat.graph.graph import IOGraph
from sxpat.labelling import patterns as patterns_engine
from sxpat.labelling.engine import label_with_patterns
from sxpat.labelling.legacy import fast_labeling
from sxpat.labelling.labelling import Labelling
from sxpat.labelling.sampling import SamplingLabeler
from sxpat.specifications import LabelingRelativeTo, LabelingType, Specifications

__all__ = ['label_graph', 'upper_bound', 'lower_bound']


def upper_bound(current_graph: IOGraph) -> Dict[str, int]:
    """`simple_max` per node: the sum of the distinct output bits reachable from it."""
    return patterns_engine.simple_bounds(current_graph)[0]


def lower_bound(current_graph: IOGraph) -> Dict[str, int]:
    """`simple_min` per node: the smallest output bit reachable from it."""
    return patterns_engine.simple_bounds(current_graph)[1]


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
        config = patterns_engine.config_for_level(specs_obj.labeling_level, column, reference)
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
                current, specs_obj.et, specs_obj,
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
                current, specs_obj.et, specs_obj,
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
