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
"""Plan validator for :class:`~unified_planning.model.planning_scheduling.PlanningSchedulingProblem`."""

from dataclasses import replace
from fractions import Fraction
from typing import Dict, List, NamedTuple, Optional, Set, Tuple, cast

import unified_planning as up
import unified_planning.engines as engines
import unified_planning.engines.mixins as mixins
from unified_planning.engines.plan_validator import TimeTriggeredPlanValidator
from unified_planning.engines.results import (
    FailedValidationReason,
    LogLevel,
    LogMessage,
    ValidationResult,
    ValidationResultStatus,
)
from unified_planning.exceptions import UPProblemDefinitionError, UPUsageError
from unified_planning.model import (
    AbstractProblem,
    Action,
    DurativeAction,
    Expression,
    MinimizeActionCosts,
    PlanQualityMetric,
    Fluent,
    FNode,
    Problem,
    ProblemKind,
    TimeInterval,
    Timepoint,
    TimepointKind,
    Timing,
)
from unified_planning.model.fluent import get_all_fluent_exp
from unified_planning.model.planning_scheduling import PlanningSchedulingProblem
from unified_planning.model.scheduling import Activity
from unified_planning.model.types import _RealType
from unified_planning.model.walkers.identitydag import IdentityDagWalker
from unified_planning.plans import (
    ActionInstance,
    ActivityInstance,
    Plan,
    PlanKind,
    PlanningSchedulingPlan,
    TimeTriggeredPlan,
)

# start and duration of each activity that occurs in the plan, by activity name
Occurrences = Dict[str, Tuple[Fraction, Fraction]]


class PlanningSchedulingPlanValidator(engines.engine.Engine, mixins.PlanValidatorMixin):
    """Validates a :class:`~unified_planning.plans.PlanningSchedulingPlan` against a
    :class:`~unified_planning.model.planning_scheduling.PlanningSchedulingProblem`.

    The plan is valid iff:

    1. each activity occurs at most once, and each mandatory activity occurs;
    2. every constraint whose scope holds is satisfied, where presences and timepoints take
       their values from the plan and static fluents their initial values;
    3. the actions and the activities, as durative actions, form a valid time-triggered plan:
       conditions, effects, durations, goals and the bounds of bounded numeric fluents (which
       makes the uses of resources respect their capacity).

    The third check is delegated to the :class:`TimeTriggeredPlanValidator`. As in the
    problem, an activity must last strictly more than 0: a problem whose activity duration was
    changed to one that admits no positive value is rejected.
    """

    def __init__(self, **options):
        engines.engine.Engine.__init__(self)
        mixins.PlanValidatorMixin.__init__(self)
        self._env: "up.environment.Environment" = up.environment.get_environment(
            options.get("environment", None)
        )

    @property
    def name(self):
        return "planning_scheduling_plan_validator"

    @staticmethod
    def supports_plan(plan_kind: PlanKind) -> bool:
        return plan_kind == PlanKind.PLANNING_SCHEDULING_PLAN

    @staticmethod
    def supported_kind() -> ProblemKind:
        kind = TimeTriggeredPlanValidator.supported_kind()
        kind.set_problem_class("PLANNING_SCHEDULING")
        kind.set_scheduling("OPTIONAL_ACTIVITIES")
        kind.set_scheduling("SCOPED_CONSTRAINTS")
        return kind

    @staticmethod
    def supports(problem_kind: ProblemKind) -> bool:
        return problem_kind <= PlanningSchedulingPlanValidator.supported_kind()

    def _validate(self, problem: AbstractProblem, plan: Plan) -> ValidationResult:
        if not isinstance(problem, PlanningSchedulingProblem):
            raise UPUsageError(
                f"{self.name} validates plans of a PlanningSchedulingProblem only."
            )
        assert isinstance(plan, PlanningSchedulingPlan)

        # 1. occurrences of the activities
        occurrences: Occurrences = {}
        for start, instance, duration in plan.timed_activities:
            name = instance.activity.name
            if (
                not problem.has_activity(name)
                or problem.get_activity(name) != instance.activity
            ):
                raise UPUsageError(
                    f"The activity {name} of the plan is not an activity of the problem."
                )
            if name in occurrences:
                return self._invalid(
                    f"The activity {name} occurs more than once in the plan."
                )
            occurrences[name] = (start, duration)
        for act in problem.activities:
            if not act.optional and act.name not in occurrences:
                return self._invalid(
                    f"The mandatory activity {act.name} does not occur in the plan."
                )

        # 2. constraints
        plan_end = max(
            (s + (d if d is not None else 0) for s, _, d in plan.timed_instances),
            default=Fraction(0),
        )
        evaluator = _ConstraintEvaluator(problem, occurrences, plan_end)
        for constraint, scope in problem.all_constraints():
            if all(evaluator.holds(s) for s in scope) and not evaluator.holds(
                constraint
            ):
                return self._invalid(f"The constraint {constraint} is violated.")

        # 3. states, on the problem and the plan where activities are durative actions
        temporal = _as_temporal_problem(problem, plan)
        result = TimeTriggeredPlanValidator(environment=self._env).validate(
            temporal.problem, temporal.plan
        )
        result = replace(result, engine_name=self.name)
        if result.metric_evaluations is not None:
            # the evaluations refer to the metrics of the problem, not of its temporal copy
            result = replace(
                result,
                metric_evaluations={
                    temporal.metric_of[m]: v
                    for m, v in result.metric_evaluations.items()
                },
            )
        if result.inapplicable_action in temporal.activity_of:
            # the activity has no ActionInstance in the original plan
            name = temporal.activity_of[result.inapplicable_action]
            log_messages = list(result.log_messages or [])
            log_messages.append(
                LogMessage(LogLevel.INFO, f"The activity {name} is not applicable.")
            )
            result = replace(
                result, inapplicable_action=None, log_messages=log_messages
            )
        return result

    def _invalid(self, msg: str) -> ValidationResult:
        return ValidationResult(
            status=ValidationResultStatus.INVALID,
            engine_name=self.name,
            log_messages=[LogMessage(LogLevel.INFO, msg)],
            metric_evaluations=None,
            reason=FailedValidationReason.UNSATISFIED_CONSTRAINTS,
        )


class _ConstraintEvaluator(IdentityDagWalker):
    """Evaluates the constraints of a problem on a plan: presences and timepoints take their
    values from the plan, static fluents their initial values."""

    def __init__(
        self,
        problem: PlanningSchedulingProblem,
        occurrences: Occurrences,
        plan_end: Fraction,
    ):
        IdentityDagWalker.__init__(
            self, problem.environment, invalidate_memoization=True
        )
        self._problem = problem
        self._occurrences = occurrences
        self._plan_end = plan_end
        self._static_fluents: Set[Fluent] = problem.get_static_fluents()

    def holds(self, expression: FNode) -> bool:
        """Returns whether the given boolean expression holds on the plan."""
        value = self._problem.environment.simplifier.simplify(self.walk(expression))
        if not value.is_bool_constant():
            raise UPProblemDefinitionError(
                f"The constraint {expression} cannot be evaluated on a plan."
            )
        return value.bool_constant_value()

    def walk_timing_exp(self, expression: FNode, args: List[FNode], **kwargs) -> FNode:
        timing = expression.timing()
        tp = timing.timepoint
        if tp.kind == TimepointKind.GLOBAL_START:
            base = Fraction(0)
        elif tp.kind == TimepointKind.GLOBAL_END:
            base = self._plan_end
        else:
            # projection scopes every timepoint by the presence of its activity
            assert tp.container in self._occurrences, f"{tp} of an absent activity"
            start, duration = self._occurrences[tp.container]
            base = start if tp.kind == TimepointKind.START else start + duration
        return self.manager.Real(Fraction(base + timing.delay))

    def walk_present_exp(self, expression: FNode, args: List[FNode], **kwargs) -> FNode:
        return self.manager.Bool(expression.presence().container in self._occurrences)

    def walk_fluent_exp(self, expression: FNode, args: List[FNode], **kwargs) -> FNode:
        fluent = expression.fluent()
        if fluent not in self._static_fluents:
            raise UPProblemDefinitionError(
                f"The constraint mentions {expression}, but only static fluents can be "
                "evaluated outside a state."
            )
        value = self._problem.initial_value(self.manager.FluentExp(fluent, args))
        if value is None:
            raise UPProblemDefinitionError(
                f"The constraint mentions {expression}, which has no initial value."
            )
        return value


class _TemporalProblem(NamedTuple):
    """A problem and a plan in which the activities that occur in the plan are durative
    actions."""

    problem: Problem
    plan: TimeTriggeredPlan
    # the activity name of each instance of an action that stands for an activity
    activity_of: Dict[ActionInstance, str]
    # the metric of the original problem of each metric of the temporal problem
    metric_of: Dict[PlanQualityMetric, PlanQualityMetric]


def _as_temporal_problem(
    problem: PlanningSchedulingProblem, plan: PlanningSchedulingPlan
) -> _TemporalProblem:
    """Returns a `Problem` and a `TimeTriggeredPlan` in which each activity that occurs in
    the plan is a durative action.

    - The bounds of bounded numeric fluents become state invariants, which the
      `TimeTriggeredPlanValidator` does not check otherwise.
    - In an action costs metric, the actions that stand for activities cost 0: an activity
      is not an action and has no cost.
    """
    env = problem.environment
    em = env.expression_manager
    temporal_problem = Problem(problem.name, env)
    Problem._clone_to_without_actions_and_metrics(problem, temporal_problem)
    for action in problem.actions:
        temporal_problem.add_action(action)
    for fluent in problem.fluents:
        if fluent.type.is_int_type() or fluent.type.is_real_type():
            f_type = cast(_RealType, fluent.type)
            for f_exp in get_all_fluent_exp(problem, fluent):
                if f_type.lower_bound is not None:
                    temporal_problem.add_state_invariant(
                        em.LE(f_type.lower_bound, f_exp)
                    )
                if f_type.upper_bound is not None:
                    temporal_problem.add_state_invariant(
                        em.LE(f_exp, f_type.upper_bound)
                    )

    timed_actions: List[Tuple[Fraction, ActionInstance, Optional[Fraction]]] = []
    activity_of: Dict[ActionInstance, str] = {}
    activity_actions: List[DurativeAction] = []
    for start, instance, duration in plan.timed_instances:
        if isinstance(instance, ActionInstance):
            timed_actions.append((start, instance, duration))
        else:
            action = _activity_to_action(instance.activity)
            temporal_problem.add_action(action)
            activity_actions.append(action)
            action_instance = ActionInstance(action)
            activity_of[action_instance] = action.name
            timed_actions.append((start, action_instance, duration))

    metric_of: Dict[PlanQualityMetric, PlanQualityMetric] = {}
    for metric in problem.quality_metrics:
        temporal_metric = metric
        if isinstance(metric, MinimizeActionCosts):
            costs: Dict[Action, Expression] = dict(metric.costs)
            costs.update((a, em.Int(0)) for a in activity_actions)
            temporal_metric = MinimizeActionCosts(costs, metric.default, env)
        temporal_problem.add_quality_metric(temporal_metric)
        metric_of[temporal_metric] = metric
    return _TemporalProblem(
        temporal_problem,
        TimeTriggeredPlan(timed_actions, env),
        activity_of,
        metric_of,
    )


def _activity_to_action(activity: Activity) -> DurativeAction:
    """Returns a durative action with the name, duration, conditions and effects of the
    activity, where the timepoints of the activity become the start and end of the action."""

    def own_timing(time: "up.model.expression.TimeExpression") -> Timing:
        timing = Timing.from_time(time)
        tp = timing.timepoint
        if tp.container is None:
            return timing
        if tp.container != activity.name:
            raise UPProblemDefinitionError(
                f"The activity {activity.name} refers to the timepoint {tp} of another activity."
            )
        return Timing(timing.delay, Timepoint(tp.kind))

    action = DurativeAction(activity.name, _env=activity._environment)
    try:
        action.set_duration_constraint(activity.duration)
    except UPProblemDefinitionError as err:
        raise UPProblemDefinitionError(
            f"The activity {activity.name} must last strictly more than 0: {err}"
        ) from err
    for interval, conditions in activity.conditions.items():
        new_interval = TimeInterval(
            own_timing(interval.lower),
            own_timing(interval.upper),
            interval.is_left_open(),
            interval.is_right_open(),
        )
        for c in conditions:
            action.add_condition(new_interval, c)
    for timing, effects in activity.effects.items():
        for e in effects:
            action._add_effect_instance(own_timing(timing), e.clone())
    for timing, simulated_effect in activity.simulated_effects.items():
        action.set_simulated_effect(own_timing(timing), simulated_effect)
    return action
