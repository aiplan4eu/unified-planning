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
#

from dataclasses import dataclass
from fractions import Fraction
import heapq
from typing import (
    Any,
    Dict,
    Generator,
    List,
    Optional,
    OrderedDict,
    Set,
    Tuple,
    Union,
    cast,
)
import warnings
import unified_planning as up
import unified_planning.environment
import unified_planning.engines as engines
import unified_planning.engines.mixins as mixins
from unified_planning.model.action import DurativeAction, InstantaneousAction
from unified_planning.model.effect import Effect, EffectKind, SimulatedEffect
from unified_planning.model.fnode import FNode
from unified_planning.model.metrics import PlanQualityMetric, MinimizeActionCosts
from unified_planning.model.state import UPState
from unified_planning.model.timing import TimeInterval, TimepointKind, Timing
from unified_planning.model.fluent import get_all_fluent_exp
from unified_planning.model.types import Type, _RealType
from unified_planning.model import (
    AbstractProblem,
    Problem,
    ProblemKind,
    State,
    MinimizeExpressionOnFinalState,
    MaximizeExpressionOnFinalState,
)
from unified_planning.model.problem_kind_versioning import LATEST_PROBLEM_KIND_VERSION
from unified_planning.engines.results import (
    ValidationResult,
    ValidationResultStatus,
    LogMessage,
    LogLevel,
    FailedValidationReason,
)
from unified_planning.engines.sequential_simulator import (
    InapplicabilityReasons,
    UPSequentialSimulator,
    evaluate_quality_metric,
)
from unified_planning.model.walkers.state_evaluator import StateEvaluator
from unified_planning.plans import SequentialPlan, PlanKind
from unified_planning.exceptions import (
    UPConflictingEffectsException,
    UPStateMissingFluentError,
    UPUsageError,
    UPProblemDefinitionError,
    UPInvalidActionError,
)
from unified_planning.plans.plan import ActionInstance
from unified_planning.plans.time_triggered_plan import TimeTriggeredPlan


class SequentialPlanValidator(engines.engine.Engine, mixins.PlanValidatorMixin):
    """
    Performs :class:`~unified_planning.plans.Plan` validation.

    If the given :class:`~unified_planning.model.Problem` has any quality metric,
    the metric is simply ignored because it predicates over the Optimality of
    the Plan, but not the Validity!
    """

    def __init__(self, **options):
        engines.engine.Engine.__init__(self)
        mixins.PlanValidatorMixin.__init__(self)
        self._env: "unified_planning.environment.Environment" = (
            unified_planning.environment.get_environment(
                options.get("environment", None)
            )
        )

    @property
    def name(self):
        return "sequential_plan_validator"

    @staticmethod
    def supports_plan(plan_kind: "up.plans.PlanKind") -> bool:
        return plan_kind == PlanKind.SEQUENTIAL_PLAN

    @staticmethod
    def supported_kind() -> ProblemKind:
        supported_kind = UPSequentialSimulator.supported_kind()
        supported_kind.set_parameters("UNBOUNDED_INT_ACTION_PARAMETERS")
        supported_kind.set_parameters("REAL_ACTION_PARAMETERS")
        supported_kind.set_conditions_kind("INTERPRETED_FUNCTIONS_IN_CONDITIONS")
        supported_kind.set_effects_kind("INTERPRETED_FUNCTIONS_IN_BOOLEAN_ASSIGNMENTS")
        supported_kind.set_effects_kind("INTERPRETED_FUNCTIONS_IN_NUMERIC_ASSIGNMENTS")
        return supported_kind

    @staticmethod
    def supports(problem_kind):
        return problem_kind <= SequentialPlanValidator.supported_kind()

    def _validate(
        self, problem: "AbstractProblem", plan: "unified_planning.plans.Plan"
    ) -> "up.engines.results.ValidationResult":
        """
        Returns True if and only if the plan given in input is a valid plan for the problem given in input.
        This means that from the initial state of the problem, by following the plan, you can reach the
        problem goal. Otherwise False is returned.

        :param problem: The problem for which the plan to validate was generated.
        :param plan: The plan that must be validated.
        :return: The generated up.engines.results.ValidationResult; a data structure containing the information
            about the plan validity and eventually some additional log messages for the user.
        """
        assert isinstance(plan, SequentialPlan)
        assert isinstance(problem, Problem)
        metric = None
        if len(problem.quality_metrics) > 0:
            if len(problem.quality_metrics) == 1:
                metric = problem.quality_metrics[0]
            else:
                raise UPProblemDefinitionError(
                    "The UP does not support more than one quality metric in the problem."
                )
        # To support infinite domain action's parameters the checks on the simulator must be disabled
        # and, if the problem is not supported for different reasons, re-raise the warning/exception
        with warnings.catch_warnings(record=True) as _:
            simulator = UPSequentialSimulator(problem, error_on_failed_checks=False)
        kind = problem.kind
        kind.unset_parameters("UNBOUNDED_INT_ACTION_PARAMETERS")
        kind.unset_parameters("REAL_ACTION_PARAMETERS")
        if not self.skip_checks and not simulator.supports(kind):
            msg: Optional[str] = (
                f"We cannot establish whether {self.name} can validate this problem!"
            )
            if self.error_on_failed_checks:
                raise up.exceptions.UPUsageError(msg)
            else:
                warnings.warn(cast(str, msg))
        if metric is not None:
            metric_value: Union[int, Fraction] = 0

        def invalid_result(
            msg: str,
            trace: List[State],
            reason: FailedValidationReason,
            inapplicable_action: Optional[ActionInstance] = None,
            calculated_interpreted_functions=None,
        ) -> ValidationResult:
            logs = [LogMessage(LogLevel.INFO, msg)]
            return ValidationResult(
                status=ValidationResultStatus.INVALID,
                engine_name=self.name,
                log_messages=logs,
                metric_evaluations=None,
                reason=reason,
                inapplicable_action=inapplicable_action,
                trace=trace,
                calculated_interpreted_functions=calculated_interpreted_functions,
            )

        msg = None
        trace: List[State] = [simulator.get_initial_state()]
        for i, ai in zip(range(1, len(plan.actions) + 1), plan.actions):
            try:
                unsat_conds, reason = simulator.get_unsatisfied_conditions(
                    trace[-1], ai
                )
                if unsat_conds:
                    assert reason == InapplicabilityReasons.VIOLATES_CONDITIONS
                    msg = f"Preconditions {unsat_conds} of {str(i)}-th action instance {str(ai)} are not satisfied."
                    return invalid_result(
                        msg,
                        trace,
                        FailedValidationReason.INAPPLICABLE_ACTION,
                        ai,
                        calculated_interpreted_functions=simulator.get_interpreted_functions_values(),
                    )

                next_state = simulator.apply_unsafe(trace[-1], ai)
                if metric is not None and (
                    metric.is_minimize_action_costs()
                    or metric.is_minimize_sequential_plan_length()
                ):
                    metric_value = evaluate_quality_metric(
                        simulator,
                        metric,
                        metric_value,
                        trace[-1],
                        ai.action,
                        ai.actual_parameters,
                        next_state,
                    )
                trace.append(next_state)
            except UPUsageError as e:
                msg = f"{str(i)}-th action instance {str(ai)} creates a UsageError: {str(e)}"
            except UPInvalidActionError as e:
                msg = f"{str(i)}-th action instance {str(ai)} creates an Invalid Action: {str(e)}"
            except UPConflictingEffectsException as e:
                msg = f"{str(i)}-th action instance {str(ai)} creates Conflicting Effects: {str(e)}"
            except UPStateMissingFluentError:
                msg = f"{str(i)}-th action instance {str(ai)} involves fluents with undefined values"

            if msg is not None:
                return invalid_result(
                    msg,
                    trace,
                    FailedValidationReason.INAPPLICABLE_ACTION,
                    ai,
                    calculated_interpreted_functions=simulator.get_interpreted_functions_values(),
                )

        try:
            unsatisfied_goals = simulator.get_unsatisfied_goals(trace[-1])
            if not unsatisfied_goals:
                metric_evaluations = None
                if metric is not None:
                    if not (
                        metric.is_minimize_action_costs()
                        or metric.is_minimize_sequential_plan_length()
                    ):
                        metric_value = evaluate_quality_metric(
                            simulator,
                            metric,
                            metric_value,
                            trace[-1],
                            ai.action,
                            ai.actual_parameters,
                            trace[-1],
                        )
                    metric_evaluations = {metric: metric_value}
                return ValidationResult(
                    ValidationResultStatus.VALID,
                    self.name,
                    [],
                    metric_evaluations,
                    trace=trace,
                    calculated_interpreted_functions=simulator.get_interpreted_functions_values(),
                )
            else:
                msg = f"Goals {unsatisfied_goals} are not satisfied by the plan."
        except UPStateMissingFluentError:
            msg = "Goals or quality metric involve fluents with undefined values in the final state."

        assert msg is not None
        return invalid_result(
            msg,
            trace,
            FailedValidationReason.UNSATISFIED_GOALS,
            calculated_interpreted_functions=simulator.get_interpreted_functions_values(),
        )


class _BoundedTypeViolation(Exception):
    """A fluent got a value outside the bounds of its numeric type."""

    def __init__(
        self, fluent: FNode, value: FNode, action_instance: Optional[ActionInstance]
    ):
        super().__init__(f"{fluent} = {value} is out of the bounds of {fluent.type}")
        self.action_instance = action_instance


def _is_within_bounds(f_type: Type, value: FNode) -> bool:
    """Returns whether value respects the bounds of f_type, if it is a numeric type."""
    if not (f_type.is_int_type() or f_type.is_real_type()):
        return True
    f_type = cast(_RealType, f_type)
    v = value.constant_value()
    lower, upper = f_type.lower_bound, f_type.upper_bound
    return (lower is None or lower <= v) and (upper is None or v <= upper)


class TimeTriggeredPlanValidator(engines.engine.Engine, mixins.PlanValidatorMixin):
    """
    Performs :class:`~unified_planning.plans.Plan` validation.

    If the given :class:`~unified_planning.model.Problem` has any quality metric,
    the metric is simply ignored because it predicates over the Optimality of
    the Plan, but not the Validity!
    """

    def __init__(self, **options):
        engines.engine.Engine.__init__(self)
        mixins.PlanValidatorMixin.__init__(self)
        self._env: "unified_planning.environment.Environment" = (
            unified_planning.environment.get_environment(
                options.get("environment", None)
            )
        )

    @property
    def name(self):
        return "time_triggered_plan_validator"

    @staticmethod
    def supports_plan(plan_kind: "up.plans.PlanKind") -> bool:
        return plan_kind == PlanKind.TIME_TRIGGERED_PLAN

    @staticmethod
    def supported_kind() -> ProblemKind:
        kind = up.model.ProblemKind(version=LATEST_PROBLEM_KIND_VERSION)
        kind.set_problem_class("ACTION_BASED")
        kind.set_typing("FLAT_TYPING")
        kind.set_typing("HIERARCHICAL_TYPING")
        kind.set_parameters("BOOL_FLUENT_PARAMETERS")
        kind.set_parameters("BOUNDED_INT_FLUENT_PARAMETERS")
        kind.set_parameters("BOOL_ACTION_PARAMETERS")
        kind.set_parameters("BOUNDED_INT_ACTION_PARAMETERS")
        kind.set_parameters("UNBOUNDED_INT_ACTION_PARAMETERS")
        kind.set_parameters("REAL_ACTION_PARAMETERS")
        kind.set_numbers("BOUNDED_TYPES")
        kind.set_problem_type("SIMPLE_NUMERIC_PLANNING")
        kind.set_problem_type("GENERAL_NUMERIC_PLANNING")
        kind.set_fluents_type("INT_FLUENTS")
        kind.set_fluents_type("REAL_FLUENTS")
        kind.set_fluents_type("OBJECT_FLUENTS")
        kind.set_conditions_kind("NEGATIVE_CONDITIONS")
        kind.set_conditions_kind("DISJUNCTIVE_CONDITIONS")
        kind.set_conditions_kind("EQUALITIES")
        kind.set_conditions_kind("EXISTENTIAL_CONDITIONS")
        kind.set_conditions_kind("UNIVERSAL_CONDITIONS")
        kind.set_effects_kind("CONDITIONAL_EFFECTS")
        kind.set_effects_kind("INCREASE_EFFECTS")
        kind.set_effects_kind("DECREASE_EFFECTS")
        kind.set_effects_kind("STATIC_FLUENTS_IN_BOOLEAN_ASSIGNMENTS")
        kind.set_effects_kind("STATIC_FLUENTS_IN_NUMERIC_ASSIGNMENTS")
        kind.set_effects_kind("STATIC_FLUENTS_IN_OBJECT_ASSIGNMENTS")
        kind.set_effects_kind("FLUENTS_IN_BOOLEAN_ASSIGNMENTS")
        kind.set_effects_kind("FLUENTS_IN_NUMERIC_ASSIGNMENTS")
        kind.set_effects_kind("FLUENTS_IN_OBJECT_ASSIGNMENTS")
        kind.set_effects_kind("FORALL_EFFECTS")
        kind.set_simulated_entities("SIMULATED_EFFECTS")
        kind.set_constraints_kind("STATE_INVARIANTS")
        kind.set_actions_cost_kind("STATIC_FLUENTS_IN_ACTIONS_COST")
        kind.set_actions_cost_kind("FLUENTS_IN_ACTIONS_COST")
        kind.set_actions_cost_kind("INT_NUMBERS_IN_ACTIONS_COST")
        kind.set_actions_cost_kind("REAL_NUMBERS_IN_ACTIONS_COST")
        kind.set_quality_metrics("ACTIONS_COST")
        kind.set_quality_metrics("MAKESPAN")
        kind.set_quality_metrics("FINAL_VALUE")
        kind.set_time("CONTINUOUS_TIME")
        kind.set_time("INTERMEDIATE_CONDITIONS_AND_EFFECTS")
        kind.set_time("TIMED_EFFECTS")
        kind.set_time("TIMED_GOALS")
        kind.set_time("DURATION_INEQUALITIES")
        kind.set_time("SELF_OVERLAPPING")
        kind.set_expression_duration("STATIC_FLUENTS_IN_DURATIONS")
        kind.set_expression_duration("FLUENTS_IN_DURATIONS")
        kind.set_expression_duration("INTERPRETED_FUNCTIONS_IN_DURATIONS")
        kind.set_expression_duration("INT_TYPE_DURATIONS")
        kind.set_expression_duration("REAL_TYPE_DURATIONS")
        kind.set_initial_state("UNDEFINED_INITIAL_SYMBOLIC")
        kind.set_initial_state("UNDEFINED_INITIAL_NUMERIC")
        kind.set_parameters("UNBOUNDED_INT_ACTION_PARAMETERS")
        kind.set_parameters("REAL_ACTION_PARAMETERS")
        kind.set_conditions_kind("INTERPRETED_FUNCTIONS_IN_CONDITIONS")
        kind.set_effects_kind("INTERPRETED_FUNCTIONS_IN_BOOLEAN_ASSIGNMENTS")
        kind.set_effects_kind("INTERPRETED_FUNCTIONS_IN_NUMERIC_ASSIGNMENTS")
        return kind

    @staticmethod
    def supports(problem_kind):
        return problem_kind <= TimeTriggeredPlanValidator.supported_kind()

    def _apply_effects(
        self,
        state: UPState,
        se: StateEvaluator,
        effects: List[
            Tuple[List[Effect], Optional[SimulatedEffect], Optional[ActionInstance]]
        ],
        problem: Problem,
    ) -> UPState:
        updates: Dict[FNode, FNode] = {}
        assigned: Dict[FNode, Optional[ActionInstance]] = {}
        # the last action instance that wrote each fluent, to blame for a bad value
        writer: Dict[FNode, Optional[ActionInstance]] = {}
        for effs, sim_eff, ai in effects:
            for eff in effs:
                changes = self._apply_effect(state, se, ai, eff, updates, problem)
                for f, v in changes.items():
                    writer[f] = ai
                    if f in assigned or (f in updates and eff.is_assignment()):
                        if f.type.is_bool_type() and assigned[f] == ai:
                            # Handle "delete before add" semantics
                            if v.bool_constant_value():
                                updates[f] = v
                        else:
                            raise UPConflictingEffectsException("Double effect")
                    else:
                        updates[f] = v
                        if eff.is_assignment():
                            assigned[f] = ai
            if sim_eff is not None:
                assert ai is not None
                fluents = [self._ground_expression(f, ai) for f in sim_eff.fluents]
                values = sim_eff.function(
                    problem,
                    state,
                    dict(zip(ai.action.parameters, ai.actual_parameters)),
                )
                for f, v in zip(fluents, values):
                    writer[f] = ai
                    if f in updates:
                        if f.type.is_bool_type() and assigned[f] == ai:
                            # Handle "delete before add" semantics
                            if v.bool_constant_value():
                                updates[f] = v
                        else:
                            raise UPConflictingEffectsException("Double effect")
                    else:
                        updates[f] = v
                        assigned[f] = ai
        for f, v in updates.items():
            if not _is_within_bounds(f.type, v):
                raise _BoundedTypeViolation(f, v, writer[f])
        return state.make_child(updated_values=updates)

    def _apply_effect(
        self,
        state: State,
        se: StateEvaluator,
        ai: Optional[ActionInstance],
        effect: Effect,
        updates: Dict[FNode, FNode],
        problem: Problem,
    ) -> Dict[FNode, FNode]:
        em = problem.environment.expression_manager
        result = {}
        for instantiated_effect in effect.expand_effect(problem):
            if self._check_condition(
                state, se, self._ground_expression(instantiated_effect.condition, ai)
            ):
                g_fluent = self._ground_expression(instantiated_effect.fluent, ai)
                if g_fluent.is_fluent_exp():
                    # The target's arguments must be evaluated in the current state, as the
                    # UPSequentialSimulator does, otherwise the update is stored under a
                    # non-normalized key that no read matches.
                    g_fluent = g_fluent.fluent()(
                        *(se.evaluate(arg, state=state) for arg in g_fluent.args)
                    )
                g_value = self._ground_expression(instantiated_effect.value, ai)
                if instantiated_effect.kind == EffectKind.ASSIGN:
                    result[g_fluent] = se.evaluate(g_value, state=state)
                else:
                    f_value = (
                        updates[g_fluent]
                        if g_fluent in updates
                        else state.get_value(g_fluent)
                    )
                    if instantiated_effect.kind == EffectKind.DECREASE:
                        result[g_fluent] = se.evaluate(
                            em.Minus(f_value, g_value), state=state
                        )
                    elif instantiated_effect.kind == EffectKind.INCREASE:
                        result[g_fluent] = se.evaluate(
                            em.Plus(f_value, g_value), state=state
                        )
        return result

    def _states_in_interval(
        self,
        trace: Dict[Fraction, State],
        start: Fraction,
        end: Optional[Fraction],
        open_interval: bool,
    ) -> Generator[Tuple[Fraction, State], None, None]:
        before_time = Fraction(-1)
        equal_time = Fraction(-1)
        inside_indexes = []
        for x in trace:
            if x < start and x > before_time:
                before_time = x
            if x <= start and x > equal_time:
                equal_time = x
            inside_indexes_condition = start < x if end is None else start < x < end
            if inside_indexes_condition:
                inside_indexes.append(x)

        if not open_interval:
            yield before_time, trace[before_time]
        # trace[equal_time] is the state in force just after start; a closed interval
        # already checked it above unless something happens exactly at start, while a
        # left-open interval must always check it (unless the interval is empty)
        if (open_interval or equal_time != before_time) and (
            end is None or start < end
        ):
            yield equal_time, trace[equal_time]
        for x in inside_indexes:
            yield x, trace[x]

    def _check_condition(
        self, state: State, se: StateEvaluator, condition: FNode
    ) -> bool:
        return se.evaluate(condition, state=state).bool_constant_value()

    def _instantiate_timing(
        self,
        timing: Timing,
        action_start: Fraction,
        action_duration: Optional[Fraction],
    ) -> Optional[Fraction]:
        if timing.is_from_start():
            return action_start + timing.delay
        elif timing.is_global():
            return None
        assert action_duration is not None
        return action_start + action_duration + timing.delay

    def _instantiate_interval(
        self,
        interval: TimeInterval,
        action_start: Fraction,
        action_duration: Optional[Fraction],
    ) -> Tuple[Fraction, Optional[Fraction], bool]:
        start = self._instantiate_timing(interval.lower, action_start, action_duration)
        assert start is not None
        return (
            start,
            self._instantiate_timing(interval.upper, action_start, action_duration),
            interval.is_left_open(),
        )

    def _ground_expression(self, formula: FNode, ai: Optional[ActionInstance]) -> FNode:
        if ai is None:
            return formula
        else:
            return formula.substitute(
                dict(zip(ai.action.parameters, ai.actual_parameters))
            )

    def _check_initial_state_bounds(self, problem: Problem):
        """
        Raises an UPProblemDefinitionError if a fluent starts outside the bounds of its
        numeric type.
        """
        explicit_values = problem.explicit_initial_values
        out_of_bounds = [
            f_exp
            for f_exp, v in explicit_values.items()
            if not _is_within_bounds(f_exp.type, v)
        ]
        # a default out of bounds matters only if some grounding falls back on it
        for f, default in problem.fluents_defaults.items():
            if not _is_within_bounds(f.type, default):
                out_of_bounds.extend(
                    f_exp
                    for f_exp in get_all_fluent_exp(problem, f)
                    if f_exp not in explicit_values
                )
        if out_of_bounds:
            raise UPProblemDefinitionError(
                "The initial state of the problem gives some fluents a value out of "
                f"the bounds of their type: {out_of_bounds}"
            )

    def _validate(
        self, problem: "AbstractProblem", plan: "unified_planning.plans.Plan"
    ) -> "up.engines.results.ValidationResult":
        """
        Returns True if and only if the plan given in input is a valid plan for the problem given in input.
        This means that from the initial state of the problem, by following the plan, you can reach the
        problem goal. Otherwise False is returned.

        :param problem: The problem for which the plan to validate was generated.
        :param plan: The plan that must be validated.
        :return: The generated up.engines.results.ValidationResult; a data structure containing the information
            about the plan validity and eventually some additional log messages for the user.
        """
        assert isinstance(plan, TimeTriggeredPlan)
        assert isinstance(problem, Problem)
        em = problem.environment.expression_manager
        se = StateEvaluator(problem=problem)
        self._check_initial_state_bounds(problem)

        # A durative action must last strictly more than 0, whatever its duration
        # constraint allows.
        for start_time, ai, duration in sorted(plan.timed_actions, key=lambda x: x[0]):
            if isinstance(ai.action, DurativeAction) and (
                duration is None or duration <= 0
            ):
                msg = (
                    f"Durative action {ai} starting at {start_time} has a "
                    f"non-positive duration: {duration}"
                )
                return ValidationResult(
                    status=ValidationResultStatus.INVALID,
                    engine_name=self.name,
                    log_messages=[LogMessage(LogLevel.INFO, msg)],
                    metric_evaluations=None,
                    reason=FailedValidationReason.INAPPLICABLE_ACTION,
                    inapplicable_action=ai,
                    trace={
                        Fraction(-1): UPState(problem.explicit_initial_values, problem)
                    },
                )

        start_actions: List[Tuple[Fraction, ActionInstance, Optional[Fraction]]] = list(
            plan.timed_actions
        )
        start_actions.sort(key=lambda x: x[0], reverse=True)

        scheduled_effects: List[
            Tuple[
                Fraction,
                int,
                List[Effect],
                Optional[SimulatedEffect],
                Optional[ActionInstance],
            ]
        ] = []
        durative_conditions: List[
            Tuple[
                Tuple[Fraction, Optional[Fraction], bool],
                int,
                FNode,
                Optional[ActionInstance],
            ]
        ] = []

        next_id = 0
        for timing, effects in problem.timed_effects.items():
            instantiated_timing = self._instantiate_timing(
                timing=timing,
                action_start=Fraction(0),
                action_duration=None,
            )
            assert instantiated_timing is not None
            scheduled_effects.append(
                (
                    instantiated_timing,
                    next_id,
                    effects,
                    None,
                    None,
                )
            )
            next_id += 1

        for interval, goals in problem.timed_goals.items():
            iint = self._instantiate_interval(
                interval=interval,
                action_start=Fraction(0),
                action_duration=None,
            )
            for g in goals:
                durative_conditions.append(
                    (
                        iint,
                        next_id,
                        g,
                        None,
                    )
                )
                next_id += 1

        # Invariants must hold in every state of the trace, including the one produced
        # by the effects at the very end of the plan: no upper bound on the interval
        for invariant in problem.state_invariants:
            durative_conditions.append(
                (
                    (Fraction(0), None, False),
                    next_id,
                    invariant,
                    None,
                )
            )
            next_id += 1

        time = Fraction(0)
        last_state = UPState(problem.explicit_initial_values, problem)
        trace: Dict[Fraction, State] = {Fraction(-1): last_state}
        scheduled_effects.sort(key=lambda x: x[0])
        while len(start_actions) + len(scheduled_effects) > 0:
            if start_actions and (
                len(scheduled_effects) == 0
                or start_actions[-1][0] <= scheduled_effects[0][0]
            ):
                start_time, ai, duration = start_actions.pop()
                if isinstance(ai.action, DurativeAction):
                    da = cast(DurativeAction, ai.action)
                    assert duration is not None  # guaranteed by the check above
                    if da.duration.is_left_open():
                        lc = em.GT(duration, da.duration.lower)
                    else:
                        lc = em.GE(duration, da.duration.lower)
                    if da.duration.is_right_open():
                        uc = em.LT(duration, da.duration.upper)
                    else:
                        uc = em.LE(duration, da.duration.upper)
                    durative_conditions.append(
                        (
                            (start_time, start_time, False),
                            next_id,
                            self._ground_expression(formula=em.And(lc, uc), ai=ai),
                            ai,
                        )
                    )
                    next_id += 1
                    for timing, event in da.effects.items():
                        real_timing = self._instantiate_timing(
                            timing=timing,
                            action_start=start_time,
                            action_duration=duration,
                        )
                        assert real_timing is not None
                        heapq.heappush(
                            scheduled_effects, (real_timing, next_id, event, None, ai)
                        )
                        next_id += 1
                    for timing, sim_eff in da.simulated_effects.items():
                        real_timing = self._instantiate_timing(
                            timing=timing,
                            action_start=start_time,
                            action_duration=duration,
                        )
                        assert real_timing is not None
                        eff: List[Effect] = []
                        heapq.heappush(
                            scheduled_effects, (real_timing, next_id, eff, sim_eff, ai)
                        )
                        next_id += 1
                    for interval, conditions in da.conditions.items():
                        real_interval = self._instantiate_interval(
                            interval=interval,
                            action_start=start_time,
                            action_duration=duration,
                        )
                        assert real_interval[1] is not None
                        for c in conditions:
                            durative_conditions.append(
                                (
                                    real_interval,
                                    next_id,
                                    self._ground_expression(formula=c, ai=ai),
                                    ai,
                                )
                            )
                            next_id += 1
                elif isinstance(ai.action, InstantaneousAction):
                    a = cast(InstantaneousAction, ai.action)
                    heapq.heappush(
                        scheduled_effects,
                        (start_time, next_id, a.effects, a.simulated_effect, ai),
                    )
                    next_id += 1
                    for c in a.preconditions:
                        durative_conditions.append(
                            (
                                (start_time, start_time, False),
                                next_id,
                                self._ground_expression(formula=c, ai=ai),
                                ai,
                            )
                        )
                        next_id += 1
                else:
                    raise NotImplementedError
                time = start_time

            elif scheduled_effects:
                time = scheduled_effects[0][0]
                now_effects: List[
                    Tuple[
                        List[Effect],
                        Optional[SimulatedEffect],
                        Optional[ActionInstance],
                    ]
                ] = []
                while scheduled_effects and scheduled_effects[0][0] == time:
                    _, _, add_effs, add_sim_effs, opt_ai = heapq.heappop(
                        scheduled_effects
                    )
                    now_effects.append((add_effs, add_sim_effs, opt_ai))
                try:
                    new_state = self._apply_effects(
                        state=last_state, se=se, effects=now_effects, problem=problem
                    )
                except UPConflictingEffectsException:
                    logs = [
                        LogMessage(LogLevel.INFO, f"Conflicting effects at time {time}")
                    ]
                    return ValidationResult(
                        status=ValidationResultStatus.INVALID,
                        engine_name=self.name,
                        log_messages=logs,
                        metric_evaluations=None,
                        reason=FailedValidationReason.INAPPLICABLE_ACTION,
                        inapplicable_action=opt_ai,
                        trace=trace,
                    )
                except _BoundedTypeViolation as e:
                    logs = [LogMessage(LogLevel.INFO, f"{e} at time {time}")]
                    return ValidationResult(
                        status=ValidationResultStatus.INVALID,
                        engine_name=self.name,
                        log_messages=logs,
                        metric_evaluations=None,
                        reason=FailedValidationReason.INAPPLICABLE_ACTION,
                        inapplicable_action=e.action_instance,
                        trace=trace,
                    )
                except UPStateMissingFluentError:
                    logs = [
                        LogMessage(
                            LogLevel.INFO, "Fluent has undefined value in the state"
                        )
                    ]
                    return ValidationResult(
                        status=ValidationResultStatus.INVALID,
                        engine_name=self.name,
                        log_messages=logs,
                        metric_evaluations=None,
                        reason=FailedValidationReason.INAPPLICABLE_ACTION,
                        inapplicable_action=opt_ai,
                        trace=trace,
                    )
                trace[time] = new_state
                last_state = new_state

        # Check (durative) conditions
        for (start, end, is_open), _, c, opt_ai in durative_conditions:
            for t, state in self._states_in_interval(
                trace=trace, start=start, end=end, open_interval=is_open
            ):
                try:
                    is_satisfied = self._check_condition(
                        state=state, se=se, condition=c
                    )
                except UPStateMissingFluentError:
                    is_satisfied = False

                if not is_satisfied:
                    if opt_ai is not None:
                        assert end is not None
                        return ValidationResult(
                            status=ValidationResultStatus.INVALID,
                            engine_name=self.name,
                            log_messages=None,
                            metric_evaluations=None,
                            reason=FailedValidationReason.INAPPLICABLE_ACTION,
                            inapplicable_action=opt_ai,
                            trace={k: v for k, v in trace.items() if k <= end},
                            calculated_interpreted_functions=se.if_values,
                        )
                    else:
                        return ValidationResult(
                            status=ValidationResultStatus.INVALID,
                            engine_name=self.name,
                            log_messages=None,
                            metric_evaluations=None,
                            reason=FailedValidationReason.UNSATISFIED_GOALS,
                            inapplicable_action=None,
                            trace={
                                k: v
                                for k, v in trace.items()
                                if end is None or k <= end
                            },
                            calculated_interpreted_functions=se.if_values,
                        )

        for g in problem.goals:
            try:
                is_satisfied = self._check_condition(
                    state=last_state, se=se, condition=g
                )
            except UPStateMissingFluentError:
                is_satisfied = False

            if not is_satisfied:
                return ValidationResult(
                    status=ValidationResultStatus.INVALID,
                    engine_name=self.name,
                    log_messages=None,
                    metric_evaluations=None,
                    reason=FailedValidationReason.UNSATISFIED_GOALS,
                    inapplicable_action=None,
                    trace=trace,
                    calculated_interpreted_functions=se.if_values,
                )

        metric_evaluations = None
        if problem.quality_metrics:
            try:
                metric_evaluations, inapplicable_ai = get_temporal_metric_evaluations(
                    problem, plan, trace, se
                )
            except UPStateMissingFluentError:
                logs = [
                    LogMessage(
                        LogLevel.INFO,
                        "Cannot evaluate quality metrics due to a fluent with undefined value",
                    )
                ]
                return ValidationResult(
                    status=ValidationResultStatus.INVALID,
                    engine_name=self.name,
                    log_messages=logs,
                    metric_evaluations=None,
                    reason=FailedValidationReason.UNSATISFIED_GOALS,
                    inapplicable_action=None,
                    trace=trace,
                )

            if inapplicable_ai is not None:
                logs = [
                    LogMessage(
                        LogLevel.INFO,
                        "Cannot evaluate quality metrics due to a fluent with undefined value",
                    )
                ]
                return ValidationResult(
                    status=ValidationResultStatus.INVALID,
                    engine_name=self.name,
                    log_messages=logs,
                    metric_evaluations=None,
                    reason=FailedValidationReason.INAPPLICABLE_ACTION,
                    inapplicable_action=inapplicable_ai,
                    trace=trace,
                )
        return ValidationResult(
            status=ValidationResultStatus.VALID,
            engine_name=self.name,
            log_messages=None,
            metric_evaluations=metric_evaluations,
            trace=trace,
        )


def get_temporal_metric_evaluations(
    problem: Problem,
    plan: TimeTriggeredPlan,
    trace: Optional[Dict[Fraction, State]] = None,
    state_evaluator: Optional[StateEvaluator] = None,
) -> Tuple[
    Optional[Dict[PlanQualityMetric, Union[int, Fraction]]], Optional[ActionInstance]
]:
    metric_evaluations: Dict[PlanQualityMetric, Union[int, Fraction]] = {}
    for quality_metric in problem.quality_metrics:
        assert isinstance(quality_metric, PlanQualityMetric)
        if quality_metric.is_minimize_makespan():
            metric_evaluations[quality_metric] = _extract_makespan(problem, plan)
        elif quality_metric.is_minimize_action_costs():
            assert trace is not None, (
                "To evaluate an action_costs metric the trace is required"
            )
            value, inapplicable_ai = _extract_action_costs(
                problem, plan, quality_metric, trace, state_evaluator
            )
            if value is not None and inapplicable_ai is None:
                metric_evaluations[quality_metric] = value
            else:
                return None, inapplicable_ai
        elif (
            quality_metric.is_minimize_expression_on_final_state()
            or quality_metric.is_maximize_expression_on_final_state()
        ):
            assert isinstance(
                quality_metric,
                (MinimizeExpressionOnFinalState, MaximizeExpressionOnFinalState),
            )
            assert trace is not None, (
                "A trace is required to evaluate a metric that minimizes or maximizes an expression on the final state"
            )
            if state_evaluator is None:
                state_evaluator = StateEvaluator(problem)
            final_state = trace[max(trace.keys())]
            metric_evaluations[quality_metric] = state_evaluator.evaluate(
                quality_metric.expression, final_state
            ).constant_value()
    if not metric_evaluations:
        return None, None
    return metric_evaluations, None


def _extract_makespan(
    problem: Problem, plan: TimeTriggeredPlan
) -> Union[int, Fraction]:
    makespan: Union[int, Fraction] = 0
    for action_start_time, _, action_duration in plan.timed_actions:
        action_end = (
            action_start_time
            if action_duration is None
            else action_start_time + action_duration
        )
        makespan = max(makespan, action_end)
    for effect_timing in problem.timed_effects:
        assert isinstance(effect_timing, Timing)
        if effect_timing.is_from_start():
            makespan = max(makespan, effect_timing.delay)
    for goal_interval in problem.timed_goals:
        assert isinstance(goal_interval, TimeInterval)
        interval_bound = goal_interval.upper
        if goal_interval.upper.is_from_end():
            interval_bound = goal_interval.lower
        makespan = max(makespan, interval_bound.delay)
    return makespan


def _extract_action_costs(
    problem: Problem,
    plan: TimeTriggeredPlan,
    quality_metric: PlanQualityMetric,
    trace: Dict[Fraction, State],
    state_evaluator: Optional[StateEvaluator] = None,
) -> Tuple[Optional[Union[int, Fraction]], Optional[ActionInstance]]:
    action_cost: Union[int, Fraction] = 0
    assert isinstance(quality_metric, MinimizeActionCosts)
    sorted_times = sorted(trace)
    if state_evaluator is None:
        state_evaluator = StateEvaluator(problem)
    for action_start_time, action_instance, _ in plan.timed_actions:
        action = action_instance.action
        parameters = action_instance.actual_parameters

        action_cost_exp = quality_metric.get_action_cost(action)
        if action_cost_exp is None:
            raise UPUsageError(
                "Can't evaluate Action cost when the cost is not set.",
                "You can explicitly set a default in the MinimizeActionCost constructor.",
            )
        if len(action.parameters) != len(parameters):
            raise UPUsageError(
                "The parameters length is different than the action's parameters length."
            )
        action_cost_exp = action_cost_exp.substitute(
            dict(zip(action.parameters, parameters))
        )
        assert isinstance(action_cost_exp, up.model.FNode)

        # The state in which the action cost is evaluated must be the one just before the action time
        pre_action_state_time = binary_search_closest_lower(
            action_start_time, sorted_times
        )
        assert pre_action_state_time is not None
        pre_action_state = trace[pre_action_state_time]
        try:
            action_cost += state_evaluator.evaluate(
                action_cost_exp, pre_action_state
            ).constant_value()
        except UPStateMissingFluentError:
            return None, action_instance

    return action_cost, None


def binary_search_closest_lower(
    target_time: Fraction, sorted_times: List[Fraction]
) -> Optional[Fraction]:
    left, right = 0, len(sorted_times) - 1
    result = None

    while left <= right:
        mid = (left + right) // 2

        if sorted_times[mid] < target_time:
            result = sorted_times[mid]
            left = mid + 1
        else:
            right = mid - 1

    return result
