# Copyright 2026 AIPlan4EU project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

from fractions import Fraction
from typing import List

from unified_planning.model.planning_scheduling import PlanningSchedulingProblem
from unified_planning.plans import (
    ActionInstance,
    ActivityInstance,
    Plan,
    PlanningSchedulingPlan,
)
from unified_planning.shortcuts import *
from unified_planning.test import TestCase


def two_activities() -> TestCase:
    """One action, `switch`, which achieves the goal, and two activities sharing a unary
    resource `line`: `a`, mandatory, and `b`, optional, both of duration 4."""
    pb = PlanningSchedulingProblem("two_activities")
    on = pb.add_fluent("on", BoolType(), default_initial_value=False)
    switch = InstantaneousAction("switch")
    switch.add_effect(on, True)
    pb.add_action(switch)
    pb.add_goal(on)
    line = pb.add_resource("line", 1)
    a = pb.add_activity("a", duration=4)
    b = pb.add_activity("b", duration=4, optional=True)
    a.uses(line)
    b.uses(line)
    # a in [0, 4], b right after it on the line
    a_then_b = PlanningSchedulingPlan(
        [
            (Fraction(0), ActionInstance(switch), None),
            (Fraction(0), ActivityInstance(a), Fraction(4)),
            (Fraction(4), ActivityInstance(b), Fraction(4)),
        ]
    )
    # b is optional
    only_a = PlanningSchedulingPlan(
        [
            (Fraction(0), ActionInstance(switch), None),
            (Fraction(2), ActivityInstance(a), Fraction(4)),
        ]
    )
    switch_at_0 = (Fraction(0), ActionInstance(switch), None)
    invalid_plans: List[Plan] = [
        # a and b overlap on the unary line
        PlanningSchedulingPlan(
            [
                switch_at_0,
                (Fraction(0), ActivityInstance(a), Fraction(4)),
                (Fraction(2), ActivityInstance(b), Fraction(4)),
            ]
        ),
        # the mandatory a is missing
        PlanningSchedulingPlan(
            [switch_at_0, (Fraction(0), ActivityInstance(b), Fraction(4))]
        ),
        # a occurs twice
        PlanningSchedulingPlan(
            [
                switch_at_0,
                (Fraction(0), ActivityInstance(a), Fraction(4)),
                (Fraction(4), ActivityInstance(a), Fraction(4)),
            ]
        ),
        # a does not last 4
        PlanningSchedulingPlan(
            [switch_at_0, (Fraction(0), ActivityInstance(a), Fraction(3))]
        ),
        # the goal is not reached
        PlanningSchedulingPlan([(Fraction(0), ActivityInstance(a), Fraction(4))]),
    ]
    return TestCase(
        problem=pb,
        solvable=True,
        valid_plans=[a_then_b, only_a],
        invalid_plans=invalid_plans,
    )
