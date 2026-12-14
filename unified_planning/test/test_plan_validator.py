# Copyright 2021-2023 AIPlan4EU project
# Copyright 2024-2026 Unified Planning library and its maintainers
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


import warnings
import unified_planning
from unified_planning.shortcuts import *
from unified_planning.test import unittest_TestCase, main
from unified_planning.test.examples import get_example_problems
from unified_planning.engines import (
    FailedValidationReason,
    SequentialPlanValidator,
    ValidationResultStatus,
    TimeTriggeredPlanValidator,
)
from unified_planning.environment import get_environment
from unified_planning.exceptions import UPProblemDefinitionError


class TestProblem(unittest_TestCase):
    def setUp(self):
        unittest_TestCase.setUp(self)
        self.problems = get_example_problems()

    def test_all(self):
        spv = SequentialPlanValidator(environment=get_environment())
        ttpv = TimeTriggeredPlanValidator(environment=get_environment())
        for p in self.problems.values():
            problem = p.problem
            for plan in p.valid_plans:
                if spv.supports(problem.kind) and spv.supports_plan(plan.kind):
                    validation_result = spv.validate(problem, plan)
                    self.assertEqual(
                        validation_result.status, ValidationResultStatus.VALID
                    )
                if ttpv.supports(problem.kind) and ttpv.supports_plan(plan.kind):
                    validation_result = ttpv.validate(problem, plan)
                    self.assertEqual(
                        validation_result.status, ValidationResultStatus.VALID
                    )
            for plan in p.invalid_plans:
                if spv.supports(problem.kind) and spv.supports_plan(plan.kind):
                    validation_result = spv.validate(problem, plan)
                    self.assertEqual(
                        validation_result.status, ValidationResultStatus.INVALID
                    )
                if ttpv.supports(problem.kind) and ttpv.supports_plan(plan.kind):
                    validation_result = ttpv.validate(problem, plan)
                    self.assertEqual(
                        validation_result.status, ValidationResultStatus.INVALID
                    )

    def test_all_from_factory(self):
        with PlanValidator(name="sequential_plan_validator") as pv:
            self.assertEqual(pv.name, "sequential_plan_validator")
            for p in self.problems.values():
                if not pv.supports(p.problem.kind):
                    continue
                if not p.valid_plans:
                    continue
                problem, plan = p.problem, p.valid_plans[0]
                validation_result = pv.validate(problem, plan)
                self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def test_all_from_factory_with_problem_kind(self):
        for p in self.problems.values():
            problem, plans = p.problem, p.valid_plans
            if not plans:
                continue
            plan = plans[0]
            pk = problem.kind
            if SequentialPlanValidator.supports(pk):
                environment = unified_planning.environment.Environment()
                environment.factory.preference_list = [
                    e for e in environment.factory.preference_list if e != "tamer"
                ]
                with environment.factory.PlanValidator(
                    problem_kind=pk, plan_kind=plan.kind
                ) as pv:
                    self.assertEqual(pv.name, "sequential_plan_validator")
                    validation_result = pv.validate(problem, plan)
                    self.assertEqual(
                        validation_result.status, ValidationResultStatus.VALID
                    )

    def test_sequential_quality_metric_evaluations(self):
        pv = SequentialPlanValidator()
        example = self.problems["basic"]
        problem, plan = example.problem, example.valid_plans[0]
        problem = problem.clone()
        problem.add_quality_metric(MinimizeSequentialPlanLength())
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, MinimizeSequentialPlanLength)
            self.assertEqual(val, 1)

        example = self.problems["locations_connected_visited_oversubscription"]
        problem, plan = example.problem, example.valid_plans[0]
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, Oversubscription)
            self.assertEqual(val, 15)

        example = self.problems["locations_connected_cost_minimize"]
        problem, plan = example.problem, example.valid_plans[0]
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, MinimizeActionCosts)
            self.assertEqual(val, 10)

    def test_temporal_quality_metric_evaluations(self):
        pv = TimeTriggeredPlanValidator()
        example = self.problems["basic_tils"]
        problem, plan = example.problem, example.valid_plans[0]
        problem = problem.clone()
        problem.add_quality_metric(MinimizeMakespan())
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, MinimizeMakespan)
            self.assertEqual(val, 8)

        # Add an action to enhance tests
        b = DurativeAction("b")
        b_duration = Fraction(3, 2)
        b.set_fixed_duration(b_duration)
        b.add_effect(EndTiming(), problem.fluent("x"), True)
        problem.add_action(b)
        plan = up.plans.TimeTriggeredPlan([(Fraction(10), b(), b_duration)])
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, MinimizeMakespan)
            self.assertEqual(val, 10 + b_duration)

        problem.add_timed_goal(
            TimeInterval(GlobalStartTiming(11 + b_duration), GlobalEndTiming()),
            problem.fluent("x"),
        )
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, MinimizeMakespan)
            self.assertEqual(val, 11 + b_duration)

        example = self.problems["matchcellar"]
        problem, plan = example.problem, example.valid_plans[0]
        problem = problem.clone()
        light_match = problem.action("light_match")
        problem.add_quality_metric(
            MinimizeActionCosts({light_match: Fraction(3, 2)}, default=2)
        )
        res = pv.validate(problem, plan)
        me = res.metric_evaluations
        assert me is not None
        self.assertEqual(len(me), 1)
        for qm, val in me.items():
            self.assertIsInstance(qm, MinimizeActionCosts)
            self.assertEqual(val, Fraction(21, 2))

        example = self.problems["timed_connected_locations"]
        problem, plan = example.problem, example.valid_plans[0]
        problem = problem.clone()
        Location = problem.user_type("Location")
        static_cost = problem.add_fluent(
            "static_cost", IntType(), default_initial_value=10, destination=Location
        )
        dynamic_cost = problem.add_fluent(
            "dynamic_cost", IntType(), default_initial_value=0, destination=Location
        )
        move = problem.action("move")
        is_connected = problem.fluent("is_connected")
        l_from = move.l_from
        l_to = move.l_to
        move.clear_conditions()
        move.add_condition(StartTiming(), is_connected(l_from, l_to))
        all_locations = problem.all_objects
        for location_obj in all_locations:
            move.add_increase_effect(StartTiming(), dynamic_cost(location_obj), 10)
        move_duration = Fraction(6, 1)
        problem.clear_actions()
        problem.add_action(move)
        l1 = problem.object("l1")
        l2 = problem.object("l2")
        l3 = problem.object("l3")
        l4 = problem.object("l4")
        l5 = problem.object("l5")
        problem.set_initial_value(is_connected(l1, l3), True)
        problem.set_initial_value(is_connected(l3, l5), True)
        problem.add_quality_metric(MinimizeActionCosts({move: static_cost(l_to)}))
        plans_costs = [
            (
                up.plans.TimeTriggeredPlan(
                    [
                        (
                            Fraction(0, 1),
                            move(l1, l3),
                            move_duration,
                        ),
                        (
                            Fraction(601, 100),
                            move(l3, l5),
                            move_duration,
                        ),
                    ]
                ),
                20,
            ),
            (
                up.plans.TimeTriggeredPlan(
                    [
                        (
                            Fraction(0, 1),
                            move(l1, l2),
                            move_duration,
                        ),
                        (
                            Fraction(601, 100),
                            move(l2, l3),
                            move_duration,
                        ),
                        (
                            Fraction(1202, 100),
                            move(l3, l5),
                            move_duration,
                        ),
                    ]
                ),
                30,
            ),
            (
                up.plans.TimeTriggeredPlan(
                    [
                        (
                            Fraction(0, 1),
                            move(l1, l2),
                            move_duration,
                        ),
                        (
                            Fraction(601, 100),
                            move(l2, l3),
                            move_duration,
                        ),
                        (
                            Fraction(1202, 100),
                            move(l3, l4),
                            move_duration,
                        ),
                        (
                            Fraction(1803, 100),
                            move(l4, l5),
                            move_duration,
                        ),
                    ]
                ),
                40,
            ),
        ]
        for plan, expected_cost in plans_costs:
            res = pv.validate(problem, plan)
            me = res.metric_evaluations
            assert me is not None
            self.assertEqual(len(me), 1)
            for qm, val in me.items():
                self.assertIsInstance(qm, MinimizeActionCosts)
                self.assertEqual(val, expected_cost)

        problem.clear_quality_metrics()
        problem.add_quality_metric(MinimizeActionCosts({move: dynamic_cost(l_to)}))
        plans_costs = [
            (
                up.plans.TimeTriggeredPlan(
                    [
                        (
                            Fraction(0, 1),
                            move(l1, l3),
                            move_duration,
                        ),
                        (
                            Fraction(601, 100),
                            move(l3, l5),
                            move_duration,
                        ),
                    ]
                ),
                10,
            ),
            (
                up.plans.TimeTriggeredPlan(
                    [
                        (
                            Fraction(0, 1),
                            move(l1, l2),
                            move_duration,
                        ),
                        (
                            Fraction(601, 100),
                            move(l2, l3),
                            move_duration,
                        ),
                        (
                            Fraction(1202, 100),
                            move(l3, l5),
                            move_duration,
                        ),
                    ]
                ),
                30,
            ),
            (
                up.plans.TimeTriggeredPlan(
                    [
                        (
                            Fraction(0, 1),
                            move(l1, l2),
                            move_duration,
                        ),
                        (
                            Fraction(601, 100),
                            move(l2, l3),
                            move_duration,
                        ),
                        (
                            Fraction(1202, 100),
                            move(l3, l4),
                            move_duration,
                        ),
                        (
                            Fraction(1803, 100),
                            move(l4, l5),
                            move_duration,
                        ),
                    ]
                ),
                60,
            ),
        ]
        for plan, expected_cost in plans_costs:
            res = pv.validate(problem, plan)
            me = res.metric_evaluations
            assert me is not None
            self.assertEqual(len(me), 1)
            for qm, val in me.items():
                self.assertIsInstance(qm, MinimizeActionCosts)
                self.assertEqual(val, expected_cost)

    def test_state_invariants(self):
        problem = self.problems["robot_loader_weak_bridge"].problem
        move = problem.action("move")
        load = problem.action("load")
        unload = problem.action("unload")
        l1, l2, l3 = [problem.object(f"l{i}") for i in range(1, 4)]
        # the plan is bad because going loaded from l3 to l1 violates a global constraint
        invalid_action = up.plans.ActionInstance(move, (ObjectExp(l3), ObjectExp(l1)))
        bad_plan = up.plans.SequentialPlan(
            [
                up.plans.ActionInstance(move, (ObjectExp(l1), ObjectExp(l3))),
                up.plans.ActionInstance(load, (ObjectExp(l3),)),
                invalid_action,
                up.plans.ActionInstance(unload, (ObjectExp(l1),)),
            ]
        )
        with PlanValidator(name="sequential_plan_validator") as pv:
            self.assertEqual(pv.name, "sequential_plan_validator")
            self.assertTrue(pv.supports(problem.kind))
            validation_result = pv.validate(problem, bad_plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
            self.assertEqual(invalid_action, validation_result.inapplicable_action)
            # when removing the trajectory constraints, the bad plan should become valid
            problem = problem.clone()
            problem.clear_trajectory_constraints()
            validation_result = pv.validate(problem, bad_plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def test_with_interpreted_functions_time_triggered(self):
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        p = self.problems["go_home_with_rain_and_interpreted_functions"]
        problem = p.problem
        for plan in p.valid_plans:
            validation_result = ttv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        for plan in p.invalid_plans:
            validation_result = ttv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)

    def test_time_triggered_effect_target_arguments_are_evaluated(self):
        # an effect's target fluent arguments must be evaluated in the current state, exactly
        # like its value: f(x + 1) applied with x := 1 must update f(2), matching what the goal
        # f(2) == 5 reads, not the un-evaluated f((1 + 1))
        f = Fluent("f", IntType(0, 5), i=IntType(0, 3))
        action = DurativeAction("act", x=IntType(1, 1))
        x = action.parameter("x")
        action.set_fixed_duration(1)
        action.add_effect(EndTiming(), f(Plus(x, 1)), 5)

        problem = Problem("ttp_target")
        problem.add_fluent(f, default_initial_value=0)
        problem.add_action(action)
        problem.add_goal(Equals(f(2), 5))

        plan = up.plans.TimeTriggeredPlan([(Fraction(0), action(Int(1)), Fraction(1))])
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def test_empty_left_open_interval_is_vacuous(self):
        # (2, 2] contains no time point, so its condition never has to hold
        done = Fluent("done")
        problem = Problem("empty_left_open_timed_goal")
        problem.add_fluent(done, default_initial_value=False)
        problem.add_timed_goal(
            LeftOpenTimeInterval(GlobalStartTiming(2), GlobalStartTiming(2)), done
        )
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        validation_result = ttv.validate(problem, up.plans.TimeTriggeredPlan([]))
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def test_state_invariant_checked_on_final_state(self):
        # the last action pushes x from 3 to 6 at its end, the very end of the plan: the
        # state it produces must satisfy the invariant x <= 5 as much as any earlier one
        x = Fluent("x", IntType())
        inc = DurativeAction("inc")
        inc.set_fixed_duration(1)
        inc.add_increase_effect(EndTiming(), x, 3)
        problem = Problem("final_state_invariant")
        problem.add_fluent(x, default_initial_value=0)
        problem.add_action(inc)
        problem.add_state_invariant(LE(x, 5))
        ttv = TimeTriggeredPlanValidator(environment=get_environment())

        one_inc = up.plans.TimeTriggeredPlan([(Fraction(0), inc(), Fraction(1))])
        validation_result = ttv.validate(problem, one_inc)
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

        two_incs = up.plans.TimeTriggeredPlan(
            [(Fraction(0), inc(), Fraction(1)), (Fraction(2), inc(), Fraction(1))]
        )
        validation_result = ttv.validate(problem, two_incs)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertEqual(
            validation_result.reason, FailedValidationReason.UNSATISFIED_GOALS
        )

    def _bounded_counter_problem(self):
        # x: int[0, 5]; inc adds 3 to x at its end, dec subtracts 3 at its end
        x = Fluent("x", IntType(0, 5))
        inc = DurativeAction("inc")
        inc.set_fixed_duration(1)
        inc.add_increase_effect(EndTiming(), x, 3)
        dec = DurativeAction("dec")
        dec.set_fixed_duration(1)
        dec.add_decrease_effect(EndTiming(), x, 3)
        problem = Problem("bounded_counter")
        problem.add_fluent(x, default_initial_value=0)
        problem.add_action(inc)
        problem.add_action(dec)
        return problem, x, inc, dec

    def test_bounded_type_upper_bound_violated(self):
        problem, x, inc, _ = self._bounded_counter_problem()
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        first, second = inc(), inc()
        # x: 0 -> 3 at time 1 -> 6 at time 3, out of int[0, 5]
        plan = up.plans.TimeTriggeredPlan(
            [(Fraction(0), first, Fraction(1)), (Fraction(2), second, Fraction(1))]
        )
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertEqual(
            validation_result.reason, FailedValidationReason.INAPPLICABLE_ACTION
        )
        self.assertIs(validation_result.inapplicable_action, second)
        # the trace stops before the out-of-bounds state
        assert isinstance(validation_result.trace, dict)
        self.assertEqual(
            [s.get_value(x()) for s in validation_result.trace.values()],
            [Int(0), Int(3)],
        )

    def test_bounded_type_transient_violation(self):
        # x goes to 6 at time 3 and back to 3 at time 5: the final state is fine, but
        # the state at time 3 is not
        problem, _, inc, dec = self._bounded_counter_problem()
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        second = inc()
        plan = up.plans.TimeTriggeredPlan(
            [
                (Fraction(0), inc(), Fraction(1)),
                (Fraction(2), second, Fraction(1)),
                (Fraction(4), dec(), Fraction(1)),
            ]
        )
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertIs(validation_result.inapplicable_action, second)

    def test_bounded_type_lower_bound_violated(self):
        problem, _, _, dec = self._bounded_counter_problem()
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        ai = dec()
        plan = up.plans.TimeTriggeredPlan([(Fraction(0), ai, Fraction(1))])
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertIs(validation_result.inapplicable_action, ai)

    def test_bounded_type_within_bounds_is_valid(self):
        # 0 -> 3 -> 0 -> 3, and 5 would be fine too: the bounds are inclusive
        problem, x, inc, dec = self._bounded_counter_problem()
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        plan = up.plans.TimeTriggeredPlan(
            [
                (Fraction(0), inc(), Fraction(1)),
                (Fraction(2), dec(), Fraction(1)),
                (Fraction(4), inc(), Fraction(1)),
            ]
        )
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        to_5 = DurativeAction("to_5")
        to_5.set_fixed_duration(1)
        to_5.add_increase_effect(EndTiming(), x, 2)
        problem.add_action(to_5)
        plan = up.plans.TimeTriggeredPlan(
            [
                (Fraction(0), inc(), Fraction(1)),
                (Fraction(2), to_5(), Fraction(1)),
            ]
        )
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def test_bounded_type_real_bounds(self):
        # r: real[0, 1]; two increases of 1/2 reach 1, a third one reaches 3/2
        r = Fluent("r", RealType(0, 1))
        half = DurativeAction("half")
        half.set_fixed_duration(1)
        half.add_increase_effect(EndTiming(), r, Fraction(1, 2))
        problem = Problem("bounded_real")
        problem.add_fluent(r, default_initial_value=0)
        problem.add_action(half)
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        first, second, third = half(), half(), half()
        plan = up.plans.TimeTriggeredPlan(
            [(Fraction(0), first, Fraction(1)), (Fraction(2), second, Fraction(1))]
        )
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        plan = up.plans.TimeTriggeredPlan(
            [
                (Fraction(0), first, Fraction(1)),
                (Fraction(2), second, Fraction(1)),
                (Fraction(4), third, Fraction(1)),
            ]
        )
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertIs(validation_result.inapplicable_action, third)

    def test_bounded_type_violated_by_timed_effect(self):
        # no action wrote x: the timed effect at time 5 did, so there is no one to blame
        problem, x, inc, _ = self._bounded_counter_problem()
        problem.add_increase_effect(GlobalStartTiming(5), x, 3)
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        plan = up.plans.TimeTriggeredPlan([(Fraction(0), inc(), Fraction(1))])
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertEqual(
            validation_result.reason, FailedValidationReason.INAPPLICABLE_ACTION
        )
        self.assertIsNone(validation_result.inapplicable_action)

    def test_bounded_type_violated_by_simulated_effect(self):
        problem, x, _, _ = self._bounded_counter_problem()
        sim = DurativeAction("sim")
        sim.set_fixed_duration(1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            sim.set_simulated_effect(
                EndTiming(),
                SimulatedEffect([x()], lambda problem, state, params: [Int(9)]),
            )
        problem.add_action(sim)
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        ai = sim()
        plan = up.plans.TimeTriggeredPlan([(Fraction(0), ai, Fraction(1))])
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
        self.assertIs(validation_result.inapplicable_action, ai)

    def _bounded_default_problem(self):
        # f(i): int[0, 5] with i in {0, 1}, and a default of 9 that add_fluent accepts
        f = Fluent("f", IntType(0, 5), i=IntType(0, 1))
        problem = Problem("bounded_default")
        problem.add_fluent(f, default_initial_value=9)
        return problem, f

    def test_bounded_type_violated_by_initial_state(self):
        # f(1) takes the out-of-bounds default: the problem itself is broken
        problem, f = self._bounded_default_problem()
        problem.set_initial_value(f(0), 0)
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        with self.assertRaises(UPProblemDefinitionError):
            ttv.validate(problem, up.plans.TimeTriggeredPlan([]))

    def test_bounded_type_unused_default_out_of_bounds(self):
        # every grounding of f is set explicitly: the bad default is never used
        problem, f = self._bounded_default_problem()
        problem.set_initial_value(f(0), 0)
        problem.set_initial_value(f(1), 5)
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        validation_result = ttv.validate(problem, up.plans.TimeTriggeredPlan([]))
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def _durative_problem_with_duration(self, set_duration):
        done = Fluent("done")
        action = DurativeAction("act")
        set_duration(action)
        action.add_effect(EndTiming(), done, True)
        problem = Problem("durative_duration")
        problem.add_fluent(done, default_initial_value=False)
        problem.add_action(action)
        problem.add_goal(done)
        return problem, action

    def _assert_invalid_duration(self, problem, action, duration):
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        ai = action()
        plan = up.plans.TimeTriggeredPlan([(Fraction(0), ai, duration)])
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(
            validation_result.status, ValidationResultStatus.INVALID, duration
        )
        self.assertEqual(
            validation_result.reason, FailedValidationReason.INAPPLICABLE_ACTION
        )
        self.assertIs(validation_result.inapplicable_action, ai)
        assert validation_result.log_messages is not None
        self.assertTrue(
            any(
                "non-positive duration" in m.message
                for m in validation_result.log_messages
            )
        )

    def _assert_valid_duration(self, problem, action, duration):
        ttv = TimeTriggeredPlanValidator(environment=get_environment())
        plan = up.plans.TimeTriggeredPlan([(Fraction(0), action(), duration)])
        validation_result = ttv.validate(problem, plan)
        self.assertEqual(validation_result.status, ValidationResultStatus.VALID)

    def test_durative_action_duration_must_be_positive(self):
        # [0, 5] admits d = 0 syntactically, but a durative action must last d > 0
        problem, action = self._durative_problem_with_duration(
            lambda a: a.set_closed_duration_interval(0, 5)
        )
        for duration in (Fraction(0), Fraction(-1), None):
            self._assert_invalid_duration(problem, action, duration)
        self._assert_valid_duration(problem, action, Fraction(1))

    def test_durative_action_negative_lower_bound(self):
        # [-1, 5] is a legal constraint, but only its positive part can be used
        problem, action = self._durative_problem_with_duration(
            lambda a: a.set_closed_duration_interval(-1, 5)
        )
        for duration in (Fraction(0), Fraction(-1)):
            self._assert_invalid_duration(problem, action, duration)
        self._assert_valid_duration(problem, action, Fraction(1))

    def test_with_interpreted_functions_sequential(self):
        spv = SequentialPlanValidator(environment=get_environment())

        p = self.problems["IF_in_conditions_complex_1"]
        problem = p.problem
        for plan in p.valid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        for plan in p.invalid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)

        p = self.problems["interpreted_functions_in_boolean_assignment"]
        problem = p.problem
        for plan in p.valid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        for plan in p.invalid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)

        p = self.problems["interpreted_functions_in_numeric_assignment"]
        problem = p.problem
        for plan in p.valid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        for plan in p.invalid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)

        p = self.problems["interpreted_functions_minimal_chain_of_assignments"]
        problem = p.problem
        for plan in p.valid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.VALID)
        for plan in p.invalid_plans:
            validation_result = spv.validate(problem, plan)
            self.assertEqual(validation_result.status, ValidationResultStatus.INVALID)
