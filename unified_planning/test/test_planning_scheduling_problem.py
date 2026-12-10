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

from unified_planning.environment import Environment
from unified_planning.exceptions import UPProblemDefinitionError, UPUsageError
from unified_planning.model.planning_scheduling import PlanningSchedulingProblem
from unified_planning.plans import (
    ActivityInstance,
    PlanKind,
    PlanningSchedulingPlan,
    TimeTriggeredPlan,
)
from unified_planning.shortcuts import *
from unified_planning.test import unittest_TestCase, main
from unified_planning.test.examples.planning_scheduling import examples


def _two_activities():
    """The `two_activities` example, with its activities `a` and `b`."""
    pb = examples.two_activities().problem
    assert isinstance(pb, PlanningSchedulingProblem)
    return pb, pb.get_activity("a"), pb.get_activity("b")


class TestPlanningSchedulingProblem(unittest_TestCase):
    def test_activities(self):
        pb, a, b = _two_activities()
        self.assertEqual(pb.activities, [a, b])
        self.assertEqual(pb.get_activity("b"), b)
        self.assertTrue(pb.has_activity("a"))
        self.assertFalse(pb.has_activity("switch"))
        self.assertTrue(a.present.is_true())
        self.assertTrue(b.present.is_present_exp())

    def test_names_are_unique(self):
        pb, a, b = _two_activities()
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_activity("a", duration=1)
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_activity("switch", duration=1)  # an action
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_activity("line", duration=1)  # a fluent
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_action(InstantaneousAction("b"))
        with self.assertRaises(UPProblemDefinitionError):
            pb.get_activity("c")

    def test_positive_duration(self):
        pb, a, b = _two_activities()
        for duration in (0, -1):
            with self.assertRaises(UPProblemDefinitionError):
                pb.add_activity("c", duration=duration)
        self.assertFalse(pb.has_activity("c"))

    def test_projection(self):
        pb, a, b = _two_activities()
        # a temporal constraint is scoped by the presence of its optional activities
        pb.add_constraint(LE(a.end, b.start))
        # a presence formula is not scoped
        pb.add_constraint(Not(b.present))
        # an empty scope does not drop the projection
        pb.add_constraint(LE(b.end, 20), scope=[])
        # a constraint over a mandatory activity only is not scoped
        pb.add_constraint(LE(GlobalStartTiming(2), a.start))
        # a given scope is added to the projection, without duplicates
        c = pb.add_activity("c", duration=2, optional=True)
        pb.add_constraint(LE(a.end, b.start), scope=[c.present, b.present])
        # a presence formula is only scoped by the given scope
        pb.add_constraint(Implies(b.present, a.present), scope=[c.present])
        scopes = [scope for _, scope in pb.constraints]
        self.assertEqual(
            scopes,
            [
                [b.present],
                [],
                [b.present],
                [],
                [b.present, c.present],
                [c.present],
            ],
        )

    def test_activity_constraints(self):
        pb, a, b = _two_activities()
        b.add_deadline(30)
        all_constraints = pb.all_constraints()
        self.assertEqual(len(pb.constraints), 0)
        self.assertEqual(len(all_constraints), 1)
        constraint, scope = all_constraints[0]
        self.assertEqual(scope, [b.present])

    def test_unknown_activity(self):
        pb, a, b = _two_activities()
        other = PlanningSchedulingProblem("other")
        c = other.add_activity("c", duration=1, optional=True)
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_constraint(LE(a.end, c.start))
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_constraint(c.present)
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_constraint(LE(a.end, b.start), scope=[c.present])
        # a timepoint that names no activity
        with self.assertRaises(UPProblemDefinitionError):
            pb.add_constraint(LE(StartTiming(), a.start))

    def test_kind(self):
        pb, a, b = _two_activities()
        kind = pb.kind
        self.assertTrue(kind.has_planning_scheduling())
        self.assertFalse(kind.has_action_based())
        self.assertTrue(kind.has_optional_activities())
        self.assertFalse(kind.has_scoped_constraints())
        self.assertTrue(kind.has_continuous_time())
        self.assertTrue(kind.has_int_fluents())
        pb.add_constraint(LE(a.end, b.start))
        self.assertTrue(pb.kind.has_scoped_constraints())

    def test_kind_without_activities(self):
        pb = PlanningSchedulingProblem("no_activities")
        x = pb.add_fluent("x", BoolType(), default_initial_value=False)
        act = InstantaneousAction("set_x")
        act.add_effect(x, True)
        pb.add_action(act)
        pb.add_goal(x)
        kind = pb.kind
        self.assertTrue(kind.has_action_based())
        self.assertFalse(kind.has_planning_scheduling())
        self.assertEqual(kind, pb.clone().kind)

    def test_activity_fluents_are_used(self):
        pb, a, b = _two_activities()
        line = pb.fluent("line")
        self.assertNotIn(line, pb.get_unused_fluents())
        self.assertNotIn(line, pb.get_static_fluents())

    def test_clone(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end, b.start))
        pb.add_constraint(Implies(b.present, LE(b.end, 10)))
        cloned = pb.clone()
        self.assertIsInstance(cloned, PlanningSchedulingProblem)
        self.assertEqual(pb, cloned)
        self.assertEqual(hash(pb), hash(cloned))
        cloned.add_constraint(LE(b.end, 30))
        self.assertNotEqual(pb, cloned)
        self.assertEqual(len(pb.constraints), 2)
        str(pb)

    def test_equality_ignores_order(self):
        def build(reverse):
            pb, a, b = _two_activities()
            c = pb.add_activity("c", duration=2, optional=True)
            constraints = [
                (LE(a.end, c.start), [b.present, c.present]),
                (LE(b.end, c.start), None),
            ]
            if reverse:
                constraints = [(e, s[::-1] if s else s) for e, s in constraints[::-1]]
            for e, s in constraints:
                pb.add_constraint(e, scope=s)
            return pb

        first, second = build(False), build(True)
        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))
        third = build(False)
        third.add_constraint(LE(third.get_activity("a").end, 50), scope=[])
        self.assertNotEqual(first, third)


class TestPlanningSchedulingPlan(unittest_TestCase):
    def test_plan(self):
        test_case = examples.two_activities()
        pb = test_case.problem
        assert isinstance(pb, PlanningSchedulingProblem)
        a_then_b, only_a = test_case.valid_plans
        assert isinstance(a_then_b, PlanningSchedulingPlan)
        self.assertEqual(a_then_b.kind, PlanKind.PLANNING_SCHEDULING_PLAN)
        self.assertEqual(len(a_then_b.timed_instances), 3)
        self.assertEqual(
            [ai.action.name for _, ai, _ in a_then_b.timed_actions], ["switch"]
        )
        a, b = pb.get_activity("a"), pb.get_activity("b")
        self.assertEqual(
            [(s, i.activity, d) for s, i, d in a_then_b.timed_activities],
            [(Fraction(0), a, Fraction(4)), (Fraction(4), b, Fraction(4))],
        )
        self.assertEqual(
            str(a_then_b),
            "PlanningSchedulingPlan:\n    0.0: switch\n    0.0: a [4.0]\n    4.0: b [4.0]",
        )

    def test_equality(self):
        a_then_b, only_a = examples.two_activities().valid_plans
        same = examples.two_activities().valid_plans[0]
        self.assertEqual(a_then_b, same)
        self.assertEqual(hash(a_then_b), hash(same))
        self.assertNotEqual(a_then_b, only_a)
        assert isinstance(a_then_b, PlanningSchedulingPlan)
        self.assertNotEqual(
            a_then_b, TimeTriggeredPlan(a_then_b.timed_actions, a_then_b.environment)
        )

    def test_replace_action_instances(self):
        a_then_b = examples.two_activities().valid_plans[0]
        assert isinstance(a_then_b, PlanningSchedulingPlan)
        no_actions = a_then_b.replace_action_instances(lambda ai: None)
        assert isinstance(no_actions, PlanningSchedulingPlan)
        self.assertEqual(no_actions.timed_actions, [])
        self.assertEqual(no_actions.timed_activities, a_then_b.timed_activities)

    def test_convert_to(self):
        test_case = examples.two_activities()
        pb, plan = test_case.problem, test_case.valid_plans[0]
        self.assertIs(plan.convert_to(PlanKind.PLANNING_SCHEDULING_PLAN, pb), plan)
        with self.assertRaises(UPUsageError):
            plan.convert_to(PlanKind.TIME_TRIGGERED_PLAN, pb)

    def test_errors(self):
        pb, a, b = _two_activities()
        # an activity needs a duration
        with self.assertRaises(UPUsageError):
            PlanningSchedulingPlan([(Fraction(0), ActivityInstance(a), None)])
        # instances from another environment
        other = PlanningSchedulingProblem("other", Environment())
        c = other.add_activity("c", duration=1)
        with self.assertRaises(UPUsageError):
            PlanningSchedulingPlan(
                [
                    (Fraction(0), ActivityInstance(a), Fraction(4)),
                    (Fraction(0), ActivityInstance(c), Fraction(1)),
                ]
            )
        # activities with parameters are not supported yet
        b.add_parameter("x", BoolType())
        with self.assertRaises(UPUsageError):
            ActivityInstance(b)


if __name__ == "__main__":
    main()
