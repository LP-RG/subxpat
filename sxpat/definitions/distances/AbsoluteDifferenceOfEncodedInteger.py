from typing import ClassVar, List, Sequence, Tuple, Type, Union
from typing_extensions import override

import itertools as it

from .DistanceSpecification import DistanceSpecification

from sxpat.graph import CGraph, IOGraph
from sxpat.graph.node import AbsDiff, If, IntConstant, PlaceHolder, Sum


__all__ = ['AbsoluteDifferenceOfEncodedInteger']


class AbsoluteDifferenceOfEncodedInteger(DistanceSpecification):
    """
        Like `AbsoluteDifferenceOfInteger`, but each wanted node is valued with a given weight,
        eg. (1, 2, 4, 8, -16) for a 5-bit two's complement output.

        Use `AbsoluteDifferenceOfEncodedInteger.with_weights(weights)` to get the distance to pass to a question.

        @authors: Vishal Rakhecha
    """

    weights: ClassVar[Tuple[int, ...]] = ()

    @classmethod
    def with_weights(cls, weights: Sequence[int]) -> Type['AbsoluteDifferenceOfEncodedInteger']:
        return type(cls.__name__, (cls,), {'weights': tuple(weights)})

    @staticmethod
    def value_nodes(name: str, operands: Sequence[str], weights: Sequence[int]) -> List[Union[IntConstant, If, Sum]]:
        """The nodes computing `sum(weight_i if operand_i else 0)`, the last one (a `Sum` called `name`) being the value."""

        if len(operands) != len(weights):
            raise ValueError(f'Got {len(weights)} weights for {len(operands)} nodes.')

        zero = IntConstant(f'{name}_zero', value=0)
        consts = [IntConstant(f'{name}_w{i}', value=w) for (i, w) in enumerate(weights)]
        bits = [If(f'{name}_b{i}', operands=(op, c, zero)) for (i, (op, c)) in enumerate(zip(operands, consts))]

        return [zero, *consts, *bits, Sum(name, operands=bits)]

    @override
    @classmethod
    def _define(cls, _0, _1,
                wanted_a: Sequence[str], wanted_b: Sequence[str],
                ) -> Tuple[CGraph, str]:

        int_a = cls.value_nodes('dist_int_a_adoei', wanted_a, cls.weights)
        int_b = cls.value_nodes('dist_int_b_adoei', wanted_b, cls.weights)
        distance = AbsDiff('dist_distance', operands=[int_a[-1], int_b[-1]])

        dist_func = CGraph(it.chain(
            (PlaceHolder(name) for name in it.chain(wanted_a, wanted_b)),
            int_a,
            int_b,
            [distance],
        ))

        return (dist_func, distance.name)

    @override
    @classmethod
    def _minimum_distance(cls, _0, wanted_a: Sequence[str]) -> int:
        return 1
