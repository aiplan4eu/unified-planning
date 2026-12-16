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

from unified_planning.engines import (
    CompilationKind,
    CompilerResult,
    FailedValidationReason,
    PlanningSchedulingPlanValidator,
    TimeTriggeredPlanValidator,
    ValidationResult,
    ValidationResultStatus,
)
from unified_planning.engines.compilers import ActivitiesRemover
from unified_planning.engines.compilers.utils import (
    GLOBAL_END_TIMEPOINT,
    GLOBAL_START_TIMEPOINT,
    ActivityTimepoint,
    TimepointBound,
    TimepointComparison,
    activities_as_actions,
    timepoint_constraints,
)
from unified_planning.environment import Environment
from unified_planning.exceptions import (
    UPProblemDefinitionError,
    UPUnsupportedProblemTypeError,
    UPUsageError,
)
from unified_planning.model.planning_scheduling import PlanningSchedulingProblem
from unified_planning.plans import (
    ActionInstance,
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


class TestPlanningSchedulingPlanValidator(unittest_TestCase):
    def _validate(self, pb, plan) -> ValidationResult:
        return PlanningSchedulingPlanValidator().validate(pb, plan)

    def _activity_plan(self, pb, *entries):
        """A plan with the action switch at 0 and the given (start, name, duration)."""
        timeline: List = [(Fraction(0), ActionInstance(pb.action("switch")), None)]
        for start, name, duration in entries:
            timeline.append(
                (
                    Fraction(start),
                    ActivityInstance(pb.get_activity(name)),
                    Fraction(duration),
                )
            )
        return PlanningSchedulingPlan(timeline)

    def test_example_plans(self):
        test_case = examples.two_activities()
        for plan in test_case.valid_plans:
            self.assertEqual(
                self._validate(test_case.problem, plan).status,
                ValidationResultStatus.VALID,
            )
        reasons = [
            self._validate(test_case.problem, plan).reason
            for plan in test_case.invalid_plans
        ]
        self.assertEqual(
            reasons,
            [
                # line below 0: a violated state invariant, which the time-triggered
                # validator reports as unsatisfied goals
                FailedValidationReason.UNSATISFIED_GOALS,
                FailedValidationReason.UNSATISFIED_CONSTRAINTS,  # a missing
                FailedValidationReason.UNSATISFIED_CONSTRAINTS,  # a twice
                FailedValidationReason.INAPPLICABLE_ACTION,  # a lasts 3
                FailedValidationReason.UNSATISFIED_GOALS,
            ],
        )

    def test_epsilon(self):
        pb, a, b = _two_activities()
        close = self._activity_plan(pb, (Fraction(1, 2), "a", 4))
        self.assertTrue(self._validate(pb, close))  # no epsilon, no separation
        pb.epsilon = 1
        result = self._validate(pb, close)
        self.assertEqual(result.status, ValidationResultStatus.INVALID)
        self.assertEqual(result.reason, FailedValidationReason.UNSATISFIED_CONSTRAINTS)
        self.assertTrue(self._validate(pb, self._activity_plan(pb, (1, "a", 4))))
        # events at the same instant are not separated
        simultaneous = self._activity_plan(pb, (0, "a", 4), (4, "b", 4))
        self.assertTrue(self._validate(pb, simultaneous))

    def test_activity_not_applicable(self):
        test_case = examples.two_activities()
        wrong_duration = test_case.invalid_plans[3]
        result = self._validate(test_case.problem, wrong_duration)
        # the activity has no ActionInstance in the plan
        self.assertIsNone(result.inapplicable_action)
        assert result.log_messages is not None
        self.assertIn("activity a", result.log_messages[-1].message)
        self.assertEqual(result.engine_name, "planning_scheduling_plan_validator")

    def test_constraints(self):
        pb, a, b = _two_activities()
        due = pb.add_fluent("due", IntType(), default_initial_value=10)
        pb.add_constraint(LE(a.end, b.start))
        pb.add_constraint(LE(b.end, due))
        valid = self._activity_plan(pb, (0, "a", 4), (5, "b", 4))
        self.assertEqual(self._validate(pb, valid).status, ValidationResultStatus.VALID)
        # projection: without b, both constraints are vacuous
        self.assertEqual(
            self._validate(pb, self._activity_plan(pb, (0, "a", 4))).status,
            ValidationResultStatus.VALID,
        )
        for invalid in (
            self._activity_plan(pb, (4, "a", 4), (0, "b", 4)),  # b before a
            self._activity_plan(pb, (0, "a", 4), (7, "b", 4)),  # b ends after due
        ):
            result = self._validate(pb, invalid)
            self.assertEqual(result.status, ValidationResultStatus.INVALID)
            self.assertEqual(
                result.reason, FailedValidationReason.UNSATISFIED_CONSTRAINTS
            )

    def test_presence_constraints(self):
        pb, a, b = _two_activities()
        pb.add_constraint(b.present)
        result = self._validate(pb, self._activity_plan(pb, (0, "a", 4)))
        self.assertEqual(result.reason, FailedValidationReason.UNSATISFIED_CONSTRAINTS)

    def test_activity_constraints(self):
        pb, a, b = _two_activities()
        b.add_deadline(6)
        valid = self._activity_plan(pb, (2, "b", 4), (6, "a", 4))
        self.assertEqual(self._validate(pb, valid).status, ValidationResultStatus.VALID)
        late = self._activity_plan(pb, (0, "a", 4), (4, "b", 4))
        self.assertEqual(
            self._validate(pb, late).reason,
            FailedValidationReason.UNSATISFIED_CONSTRAINTS,
        )

    def test_metrics(self):
        test_case = examples.two_activities()
        pb = test_case.problem.clone()
        pb.add_quality_metric(MinimizeMakespan())
        a_then_b = test_case.valid_plans[0]
        makespan = pb.quality_metrics[0]
        evaluations = self._validate(pb, a_then_b).metric_evaluations
        self.assertEqual(evaluations, {makespan: 8})

    def test_action_costs(self):
        test_case = examples.two_activities()
        a_then_b = test_case.valid_plans[0]
        for default, expected in ((None, 3), (5, 3)):
            pb = test_case.problem.clone()
            switch = pb.action("switch")
            costs = MinimizeActionCosts({switch: 3}, default=default)
            pb.add_quality_metric(costs)
            result = self._validate(pb, a_then_b)
            self.assertEqual(result.status, ValidationResultStatus.VALID)
            # activities are not actions and cost nothing, even with a default cost;
            # the evaluation refers to the metric of the problem
            self.assertEqual(result.metric_evaluations, {costs: expected})

    def test_factory(self):
        test_case = examples.two_activities()
        plan = test_case.valid_plans[0]
        with PlanValidator(
            problem_kind=test_case.problem.kind, plan_kind=plan.kind
        ) as validator:
            self.assertEqual(validator.name, "planning_scheduling_plan_validator")
            self.assertTrue(validator.validate(test_case.problem, plan))

    def test_errors(self):
        pb, a, b = _two_activities()
        # a constraint over a fluent that changes
        on = pb.fluent("on")
        pb.add_constraint(Implies(on, LE(a.end, 10)))
        with self.assertRaises(UPProblemDefinitionError):
            self._validate(pb, self._activity_plan(pb, (0, "a", 4)))

        pb, a, b = _two_activities()
        # an activity of another problem
        other = PlanningSchedulingProblem("other")
        c = other.add_activity("c", duration=1)
        plan = PlanningSchedulingPlan([(Fraction(0), ActivityInstance(c), Fraction(1))])
        with self.assertRaises(UPUsageError):
            self._validate(pb, plan)

        # a duration changed to 0 on the activity is rejected at validation
        pb, a, b = _two_activities()
        b.set_fixed_duration(0)
        plan = self._activity_plan(pb, (0, "a", 4), (5, "b", 0))
        with self.assertRaises(UPProblemDefinitionError):
            self._validate(pb, plan)

        # an activity lasting 0 in a plan is not applicable
        pb, a, b = _two_activities()
        b.set_duration_bounds(0, 4)
        plan = self._activity_plan(pb, (0, "a", 4), (5, "b", 0))
        self.assertEqual(
            self._validate(pb, plan).reason, FailedValidationReason.INAPPLICABLE_ACTION
        )


class TestActivityHelpers(unittest_TestCase):
    """`activities_as_actions` and `timepoint_constraints`, which the compiler and
    the engines that support activities share."""

    def _split(self, pb: PlanningSchedulingProblem):
        new_problem, activities = activities_as_actions(pb, "new")
        return new_problem, activities, timepoint_constraints(pb, activities.present)

    def test_activities_as_actions(self):
        pb, a, b = _two_activities()
        pb.add_quality_metric(MinimizeMakespan())
        new_problem, activities, items = self._split(pb)
        self.assertEqual(items, [])
        self.assertEqual(new_problem.name, "new")
        self.assertEqual(activities_as_actions(pb)[0].name, pb.name)
        # the actions of the problem are kept, with no quality metric
        self.assertIs(new_problem.action("switch"), pb.action("switch"))
        self.assertEqual(new_problem.quality_metrics, [])
        self.assertEqual(set(activities.action_of), {"a", "b"})
        present_a, present_b = activities.present["a"], activities.present["b"]
        # a is mandatory, b optional
        self.assertIn(present_a, new_problem.goals)
        self.assertNotIn(present_b, new_problem.goals)
        action = activities.action_of["a"]
        # the action of a requires a to be absent at its start, and makes it present
        conditions = [c for cs in action.conditions.values() for c in cs]
        self.assertIn(Not(present_a), conditions)
        effects = [e for es in action.effects.values() for e in es]
        self.assertTrue(any(e.fluent == present_a for e in effects))
        # a plan of the temporal problem goes back to a PlanningSchedulingPlan
        plan = TimeTriggeredPlan(
            [
                (Fraction(0), ActionInstance(pb.action("switch")), None),
                (Fraction(0), ActionInstance(action), Fraction(4)),
            ]
        )
        back = activities.to_planning_scheduling_plan(pb, plan)
        instances = [i for _, i, _ in back.timed_instances]
        self.assertIsInstance(instances[0], ActionInstance)
        assert isinstance(instances[1], ActivityInstance)
        self.assertEqual(instances[1].activity, a)
        # the instances of the ignored actions are dropped
        without_switch = activities.to_planning_scheduling_plan(pb, plan, {"switch"})
        self.assertEqual(len(without_switch.timed_instances), 1)

    def test_parameters_are_unsupported(self):
        pb, a, b = _two_activities()
        a.add_parameter("x", BoolType())
        with self.assertRaises(UPUnsupportedProblemTypeError):
            activities_as_actions(pb)

    def test_comparisons(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end + 1, b.start))
        pb.add_constraint(Equals(a.start, 3))
        pb.add_constraint(Not(LE(b.end, a.start)))
        _, activities, items = self._split(pb)
        start_a = ActivityTimepoint(a, TimepointKind.START)
        end_a = ActivityTimepoint(a, TimepointKind.END)
        start_b = ActivityTimepoint(b, TimepointKind.START)
        end_b = ActivityTimepoint(b, TimepointKind.END)
        self.assertTrue(all(isinstance(i, TimepointComparison) for i in items))
        bounds = [c.bounds for c in items if isinstance(c, TimepointComparison)]
        self.assertEqual(
            bounds,
            [
                [TimepointBound(end_a, Fraction(1), start_b, False)],
                [
                    TimepointBound(
                        start_a, Fraction(-3), GLOBAL_START_TIMEPOINT, False
                    ),
                    TimepointBound(GLOBAL_START_TIMEPOINT, Fraction(3), start_a, False),
                ],
                # not (end(b) <= start(a)) is start(a) < end(b)
                [TimepointBound(start_a, Fraction(0), end_b, True)],
            ],
        )
        # b is optional: the comparisons that mention it are scoped by its presence
        scopes = [c.scope for c in items if isinstance(c, TimepointComparison)]
        self.assertEqual(scopes, [[b], [], [b]])

    def test_presence_goals(self):
        pb, a, b = _two_activities()
        c = pb.add_activity("c", duration=2, optional=True)
        pb.add_constraint(Implies(b.present, c.present))
        # scoped by the presence of b, by projection
        pb.add_constraint(And(c.present, LE(a.end, b.start + 10)))
        _, activities, items = self._split(pb)
        present_b, present_c = activities.present["b"], activities.present["c"]
        goals = [i for i in items if not isinstance(i, TimepointComparison)]
        comparisons = [i for i in items if isinstance(i, TimepointComparison)]
        self.assertEqual(
            goals,
            [
                Implies(And(), Implies(present_b, present_c)),
                Implies(And(present_b), present_c),
            ],
        )
        self.assertEqual(len(comparisons), 1)
        self.assertEqual(comparisons[0].scope, [b])

    def test_scope(self):
        pb, a, b = _two_activities()
        flag = pb.add_fluent("flag", BoolType(), default_initial_value=False)
        # a false static scope disables the constraint, a true one is dropped
        pb.add_constraint(LE(a.end, b.start), scope=[flag])
        pb.add_constraint(LE(a.end, b.start), scope=[Not(flag)])
        _, _, items = self._split(pb)
        self.assertEqual(len(items), 1)
        assert isinstance(items[0], TimepointComparison)
        self.assertEqual(items[0].scope, [b])
        # a negated presence is not supported
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end, 10), scope=[Not(b.present)])
        with self.assertRaises(UPUnsupportedProblemTypeError):
            self._split(pb)

    def test_end_of_the_plan(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end, GlobalEndTiming()))  # always true: dropped
        pb.add_constraint(LE(GlobalEndTiming(), a.end + 10))  # a horizon
        _, _, items = self._split(pb)
        assert len(items) == 1 and isinstance(items[0], TimepointComparison)
        self.assertEqual(
            items[0].bounds,
            [
                TimepointBound(
                    GLOBAL_END_TIMEPOINT,
                    Fraction(-10),
                    ActivityTimepoint(a, TimepointKind.END),
                    False,
                )
            ],
        )
        # a lower bound on the end of the plan is not supported
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end + 1, GlobalEndTiming()))
        with self.assertRaises(UPUnsupportedProblemTypeError):
            self._split(pb)

    def test_unsupported(self):
        cases = [
            lambda a, b: Or(LE(a.end, b.start), LE(b.end, a.start)),
            lambda a, b: LE(Plus(a.end, b.start), 12),
            lambda a, b: Not(Equals(a.end, b.start)),
        ]
        for case in cases:
            pb, a, b = _two_activities()
            pb.add_constraint(case(a, b))
            with self.assertRaises(UPUnsupportedProblemTypeError):
                self._split(pb)


class TestActivitiesRemover(unittest_TestCase):
    def _compile(self, pb) -> CompilerResult:
        with Compiler(
            compilation_kind=CompilationKind.ACTIVITIES_REMOVING, problem_kind=pb.kind
        ) as compiler:
            return compiler.compile(pb)

    def _check(self, pb, entries, expected, original=None):
        """Builds the plan of the compiled problem with the action switch at 0 and the
        given (start, name, duration) of the actions of the activities and of the timers,
        and checks that the TimeTriggeredPlanValidator gives the `expected` verdict on it,
        and our validator the `original` one (by default, the same) on the plan mapped
        back, which has no timers."""
        res = self._compile(pb)
        compiled = res.problem
        assert isinstance(compiled, Problem)
        timeline: List = [
            (Fraction(0), ActionInstance(compiled.action("switch")), None)
        ]
        for start, name, duration in entries:
            timeline.append(
                (
                    Fraction(start),
                    ActionInstance(compiled.action(name)),
                    Fraction(duration),
                )
            )
        plan = TimeTriggeredPlan(sorted(timeline, key=lambda e: e[0]))
        if pb.epsilon is not None:
            # the TimeTriggeredPlanValidator ignores the epsilon: the plans must respect it
            gap = plan.extract_epsilon(compiled)
            self.assertTrue(gap is None or gap >= pb.epsilon)
        compiled_valid = bool(TimeTriggeredPlanValidator().validate(compiled, plan))
        self.assertEqual(compiled_valid, expected)
        assert res.plan_back_conversion is not None
        back = res.plan_back_conversion(plan)
        assert isinstance(back, PlanningSchedulingPlan)
        activities = [e for e in entries if pb.has_activity(e[1])]
        self.assertEqual(len(back.timed_instances), len(activities) + 1)
        original_valid = bool(PlanningSchedulingPlanValidator().validate(pb, back))
        self.assertEqual(original_valid, expected if original is None else original)

    def test_kind(self):
        pb, a, b = _two_activities()
        pb.add_constraint(And(LE(a.end + 1, b.start), LE(b.end, a.start + 12)))
        compiled = self._compile(pb).problem
        assert compiled is not None
        kind = compiled.kind
        self.assertTrue(kind.has_action_based())
        self.assertFalse(kind.has_intermediate_conditions_and_effects())
        self.assertFalse(kind.has_planning_scheduling())
        self.assertFalse(kind.has_optional_activities())
        self.assertFalse(kind.has_scoped_constraints())
        resulting = ActivitiesRemover.resulting_problem_kind(pb.kind)
        self.assertTrue(kind <= resulting)

    def test_example_plans(self):
        test_case = examples.two_activities()
        res = self._compile(test_case.problem)
        compiled = res.problem
        assert isinstance(compiled, Problem)
        assert res.plan_back_conversion is not None
        for plan in test_case.valid_plans:
            assert isinstance(plan, PlanningSchedulingPlan)
            compiled_plan = TimeTriggeredPlan(
                [
                    (
                        start,
                        ActionInstance(compiled.action(instance.activity.name))
                        if isinstance(instance, ActivityInstance)
                        else instance,
                        duration,
                    )
                    for start, instance, duration in plan.timed_instances
                ]
            )
            self.assertTrue(
                TimeTriggeredPlanValidator().validate(compiled, compiled_plan)
            )
            self.assertEqual(res.plan_back_conversion(compiled_plan), plan)

    def test_at_most_once_and_mandatory(self):
        pb, a, b = _two_activities()
        self._check(pb, [(0, "a", 4)], True)
        self._check(pb, [(0, "a", 4), (5, "a", 4)], False)
        self._check(pb, [(0, "b", 4)], False)

    def test_presence_constraints(self):
        pb, a, b = _two_activities()
        pb.add_constraint(b.present)
        self._check(pb, [(0, "a", 4)], False)
        self._check(pb, [(0, "a", 4), (5, "b", 4)], True)

    def test_lower_bound(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end, b.start))
        self._check(pb, [(0, "a", 4), (5, "b", 4)], True)
        self._check(pb, [(5, "a", 4), (0, "b", 4)], False)
        # a non-strict lower bound is enforced as a strict one
        self._check(pb, [(0, "a", 4), (4, "b", 4)], False, original=True)

    def test_lower_bound_from_an_optional_activity(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(b.end, a.start))
        self._check(pb, [(0, "b", 4), (5, "a", 4)], True)
        self._check(pb, [(0, "a", 4)], True)
        # b may not start after a
        self._check(pb, [(0, "a", 4), (5, "b", 4)], False)
        # nor at the same instant
        self._check(pb, [(0, "a", 4), (0, "b", 4)], False)

    def test_window(self):
        pb, a, b = _two_activities()
        pb.add_constraint(And(LE(a.start + 5, b.start), LE(b.end, a.start + 14)))
        # wait_1 lasts 5 from after a's start; deadline_2 lasts at most 14 from before
        # a's start, and ends after b's end
        timers = [(1, "deadline_2", 14), (3, "wait_1", 5)]
        self._check(pb, [(2, "a", 4), (9, "b", 4)] + timers, True)
        self._check(pb, [(2, "a", 4), (6, "b", 4)] + timers, False)
        self._check(pb, [(2, "a", 4), (13, "b", 4)] + timers, False)
        # b's end must come before the end of the timer
        self._check(pb, [(2, "a", 4), (11, "b", 4)] + timers, False, original=True)
        late_timers = [(Fraction(3, 2), "deadline_2", 14), (3, "wait_1", 5)]
        self._check(pb, [(2, "a", 4), (11, "b", 4)] + late_timers, True)
        # without an epsilon, a deadline from an activity is enforced as a strict one
        self._check(pb, [(2, "a", 4), (12, "b", 4)] + late_timers, False, True)
        # the timers are placed with respect to a
        for misplaced in (
            [(1, "deadline_2", 14), (2, "wait_1", 5)],
            [(2, "deadline_2", 14), (3, "wait_1", 5)],
            [(3, "wait_1", 5)],
        ):
            self._check(pb, [(2, "a", 4), (9, "b", 4)] + misplaced, False, True)
        # the same deadline with a negative offset
        pb, a, b = _two_activities()
        pb.add_constraint(LE(Minus(b.end, 14), a.start))
        self._check(pb, [(2, "a", 4), (9, "b", 4), (1, "deadline_1", 14)], True)
        self._check(pb, [(2, "a", 4), (13, "b", 4), (1, "deadline_1", 14)], False)

    def test_deadline_for_an_optional_activity(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(b.end, a.start + 14))
        self._check(pb, [(2, "a", 4), (9, "b", 4), (1, "deadline_1", 14)], True)
        # b absent: the timer may end
        self._check(pb, [(2, "a", 4), (1, "deadline_1", 14)], True)
        # b may not start after the timer ended, nor when it ends
        self._check(pb, [(2, "a", 4), (16, "b", 4), (1, "deadline_1", 14)], False)
        self._check(pb, [(2, "a", 4), (15, "b", 4), (1, "deadline_1", 14)], False)
        # the timer starts before a, so a cannot start at time 0
        self._check(pb, [(0, "a", 4), (5, "b", 4)], False, original=True)

    def test_strict_deadline(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LT(b.end, a.start + 14))
        timer = [(Fraction(3, 2), "deadline_1", 14)]
        self._check(pb, [(2, "a", 4), (11, "b", 4)] + timer, True)
        self._check(pb, [(2, "a", 4), (12, "b", 4)] + timer, False)

    def test_offset_from_the_end(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end + 3, b.start))
        self._check(pb, [(0, "a", 4), (5, "wait_1", 3), (9, "b", 4)], True)
        self._check(pb, [(0, "a", 4), (3, "wait_1", 3), (7, "b", 4)], False, True)
        self._check(pb, [(0, "a", 4), (5, "wait_1", 3), (6, "b", 4)], False)

    def test_duration_interval(self):
        pb, a, b = _two_activities()
        a.set_duration_bounds(10, 15)
        b.set_duration_bounds(10, 15)
        pb.add_constraint(LE(a.start + 12, b.start))
        pb.add_constraint(LE(a.end, a.start + 12))  # a lasts at most 12
        pb.add_constraint(LE(a.end + 1, b.end))
        timers = [(2, "wait_1", 12), (0, "deadline_2", 12), (14, "wait_3", 1)]
        self._check(pb, [(1, "a", 10), (15, "b", 10)] + timers, True)
        self._check(pb, [(1, "a", 12), (15, "b", 10)] + timers, False, True)
        self._check(pb, [(1, "a", 13), (15, "b", 10)] + timers, False)

    def test_global_timepoints(self):
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.start, GlobalStartTiming()))  # a starts at 0
        self._check(pb, [(0, "a", 4)], True)
        self._check(pb, [(1, "a", 4)], False)
        pb, a, b = _two_activities()
        pb.add_constraint(LE(b.start + 1, GlobalStartTiming()))  # b cannot occur
        self._check(pb, [(0, "a", 4)], True)
        self._check(pb, [(0, "a", 4), (5, "b", 4)], False)
        pb, a, b = _two_activities()
        pb.add_constraint(LE(a.end, GlobalEndTiming()))  # always true
        self._check(pb, [(0, "a", 4)], True)

    def test_scope_with_a_static_fluent(self):
        for initial, enforced in ((True, True), (False, False)):
            pb, a, b = _two_activities()
            allowed = pb.add_fluent(
                "allowed", BoolType(), default_initial_value=initial
            )
            pb.add_constraint(LE(a.end + 1, b.start), scope=[allowed])
            self._check(pb, [(0, "a", 4), (4, "b", 4)], not enforced)
            # a false scope drops the constraint, and with it the timer
            timer = [(5, "wait_1", 1)] if enforced else []
            self._check(pb, [(0, "a", 4), (7, "b", 4)] + timer, True)

    def test_release_dates_and_deadlines(self):
        pb, a, b = _two_activities()
        a.add_release_date(2)
        b.add_deadline(12)
        self._check(pb, [(3, "a", 4)], True)
        self._check(pb, [(1, "a", 4)], False)
        self._check(pb, [(2, "a", 4)], False, original=True)
        self._check(pb, [(3, "a", 4), (8, "b", 4)], True)  # the deadline is exact
        self._check(pb, [(3, "a", 4), (9, "b", 4)], False)

    def _with_epsilon(self, constraint):
        """The two-activity problem with an epsilon of 1 and the given constraint."""
        pb, a, b = _two_activities()
        pb.epsilon = 1
        pb.add_constraint(constraint(a, b))
        return pb

    def test_epsilon_lower_bounds(self):
        # k = 0: a timer from b's start, so that a may end when b starts
        pb = self._with_epsilon(lambda a, b: LE(a.end, b.start))
        self._check(pb, [(0, "a", 4), (4, "b", 4), (3, "deadline_1", 2)], True)
        self._check(pb, [(5, "a", 4), (0, "b", 4)], False)
        # from an optional activity
        pb = self._with_epsilon(lambda a, b: LE(b.end, a.start))
        self._check(pb, [(2, "a", 4), (1, "deadline_1", 2)], True)
        self._check(pb, [(0, "b", 4), (4, "a", 4), (3, "deadline_1", 2)], True)
        self._check(pb, [(2, "a", 4), (7, "b", 4), (1, "deadline_1", 2)], False)
        # k = epsilon: a flag at a's end
        pb = self._with_epsilon(lambda a, b: LE(a.end + 1, b.start))
        self._check(pb, [(0, "a", 4), (5, "b", 4)], True)
        self._check(pb, [(0, "a", 4), (4, "b", 4)], False)
        # k >= 3 epsilon: a timer of k - 2 epsilon
        pb = self._with_epsilon(lambda a, b: LE(a.start + 5, b.start))
        self._check(pb, [(0, "a", 4), (1, "wait_1", 3), (5, "b", 4)], True)
        self._check(pb, [(0, "a", 4), (1, "wait_1", 3), (4, "b", 4)], False)
        pb = self._with_epsilon(lambda a, b: LT(a.start + 5, b.start))
        self._check(pb, [(0, "a", 4), (1, "wait_1", 4), (6, "b", 4)], True)
        self._check(pb, [(0, "a", 4), (1, "wait_1", 3), (5, "b", 4)], False)
        # epsilon < k < 3 epsilon: a timer of epsilon, which loses the plans with q in
        # [p + k, p + 3 epsilon)
        pb = self._with_epsilon(lambda a, b: LE(a.end + 2, b.start))
        self._check(pb, [(0, "a", 4), (5, "wait_1", 1), (6, "b", 4)], False, True)
        self._check(pb, [(0, "a", 4), (5, "wait_1", 1), (7, "b", 4)], True)

    def test_epsilon_deadlines(self):
        pb = self._with_epsilon(lambda a, b: LE(b.end, a.start + 12))
        timer = [(1, "deadline_1", 14)]
        self._check(pb, [(2, "a", 4), (10, "b", 4)] + timer, True)
        self._check(pb, [(2, "a", 4), (11, "b", 4)] + timer, False)
        pb = self._with_epsilon(lambda a, b: LT(b.end, a.start + 12))
        self._check(pb, [(2, "a", 4), (9, "b", 4), (1, "deadline_1", 13)], True)
        self._check(pb, [(2, "a", 4), (10, "b", 4), (1, "deadline_1", 14)], False)

    def test_epsilon_release_dates_and_deadlines(self):
        pb, a, b = _two_activities()
        pb.epsilon = 1
        a.add_release_date(2)
        b.add_deadline(12)
        self._check(pb, [(2, "a", 4)], True)
        self._check(pb, [(1, "a", 4)], False)
        self._check(pb, [(2, "a", 4), (8, "b", 4)], True)
        self._check(pb, [(2, "a", 4), (9, "b", 4)], False)
        # no timed effect less than epsilon after the start of the plan
        pb, a, b = _two_activities()
        pb.epsilon = 1
        a.add_release_date(Fraction(1, 2))
        compiled = self._compile(pb).problem
        assert isinstance(compiled, Problem)
        self.assertEqual([t.delay for t in compiled.timed_effects], [0])
        self._check(pb, [(1, "a", 4)], True)
        self._check(pb, [(0, "a", 4)], False)
        # a strict deadline from the start of the plan
        pb = self._with_epsilon(lambda a, b: LT(b.end, 12))
        self._check(pb, [(0, "a", 4), (7, "b", 4)], True)
        self._check(pb, [(0, "a", 4), (8, "b", 4)], False)

    def test_epsilon_equalities(self):
        pb = self._with_epsilon(lambda a, b: Equals(a.end, b.start))
        timers = [(3, "deadline_1", 2), (3, "deadline_2", 2)]
        self._check(pb, [(0, "a", 4), (4, "b", 4)] + timers, True)
        self._check(pb, [(0, "a", 4), (5, "b", 4)] + timers, False)
        self._check(pb, [(0, "a", 4), (3, "deadline_2", 2)], True)  # b is absent
        pb = self._with_epsilon(lambda a, b: Equals(b.start, a.start + 5))
        timers = [(1, "deadline_1", 7), (3, "wait_2", 3)]
        self._check(pb, [(2, "a", 4), (7, "b", 4)] + timers, True)
        self._check(pb, [(2, "a", 4), (8, "b", 4)] + timers, False)

    def test_metrics(self):
        test_case = examples.two_activities()
        pb = test_case.problem.clone()
        assert isinstance(pb, PlanningSchedulingProblem)
        pb.add_constraint(LE(pb.get_activity("a").end + 1, pb.get_activity("b").start))
        switch = pb.action("switch")
        pb.add_quality_metric(MinimizeActionCosts({switch: 3}, default=5))
        compiled = self._compile(pb).problem
        assert isinstance(compiled, Problem)
        costs = compiled.quality_metrics[0]
        assert isinstance(costs, MinimizeActionCosts)
        self.assertEqual(costs.get_action_cost(compiled.action("switch")), Int(3))
        self.assertEqual(costs.get_action_cost(compiled.action("a")), Int(0))
        self.assertEqual(costs.get_action_cost(compiled.action("wait_1")), Int(0))

    def test_factory(self):
        pb, a, b = _two_activities()
        with Compiler(
            compilation_kind=CompilationKind.ACTIVITIES_REMOVING, problem_kind=pb.kind
        ) as compiler:
            self.assertEqual(compiler.name, "activities_remover")

    def test_unsupported(self):
        def make(constraint, scope=None):
            pb, a, b = _two_activities()
            c = pb.add_activity("c", duration=2, optional=True)
            pb.add_constraint(constraint(pb, a, b, c), scope=scope and scope(c))
            return pb

        cases = [
            lambda pb, a, b, c: Equals(a.end, b.start),  # needs an epsilon
            lambda pb, a, b, c: Or(LE(a.end, b.start), LE(b.end, a.start)),
            lambda pb, a, b, c: LT(b.end, 12),  # needs an epsilon
            lambda pb, a, b, c: LE(a.end + 1, GlobalEndTiming()),
            lambda pb, a, b, c: LE(GlobalEndTiming(), a.end + 10),
        ]
        for case in cases:
            pb = make(case)
            with self.assertRaises(UPUnsupportedProblemTypeError):
                self._compile(pb)
        # a scope with a third activity
        pb = make(lambda pb, a, b, c: LE(a.end, b.start), scope=lambda c: [c.present])
        with self.assertRaises(UPUnsupportedProblemTypeError):
            self._compile(pb)
        # an equality with an offset too close to the epsilon
        pb = make(lambda pb, a, b, c: Equals(b.start, a.start + 2))
        pb.epsilon = 1
        with self.assertRaises(UPUnsupportedProblemTypeError):
            self._compile(pb)

    def test_non_static_fluent(self):
        pb, a, b = _two_activities()
        pb.add_constraint(Implies(pb.fluent("on"), LE(a.end, 10)))
        with self.assertRaises(UPProblemDefinitionError):
            self._compile(pb)


if __name__ == "__main__":
    main()
