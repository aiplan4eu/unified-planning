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
"""This module defines different utility functions for the compilers."""

import warnings
from fractions import Fraction
import unified_planning as up
from unified_planning.exceptions import (
    UPConflictingEffectsException,
    UPProblemDefinitionError,
    UPUnsupportedProblemTypeError,
    UPUsageError,
)
from unified_planning.environment import Environment
from unified_planning.model.contingent import SensingAction
from unified_planning.model import (
    FNode,
    TimeInterval,
    Action,
    InstantaneousAction,
    DurativeAction,
    Problem,
    Effect,
    Expression,
    Fluent,
    BoolExpression,
    NumericConstant,
    SimulatedEffect,
    Parameter,
    DurationInterval,
    TimePointInterval,
    PlanQualityMetric,
    MinimizeActionCosts,
    MinimizeExpressionOnFinalState,
    MaximizeExpressionOnFinalState,
    Oversubscription,
    TemporalOversubscription,
    AbstractProblem,
    Timepoint,
    TimepointKind,
    Timing,
    StartTiming,
)
from unified_planning.model.planning_scheduling import PlanningSchedulingProblem
from unified_planning.model.scheduling import Activity
from unified_planning.model.walkers.identitydag import IdentityDagWalker
from unified_planning.plans import (
    ActionInstance,
    ActivityInstance,
    Plan,
    PlanningSchedulingPlan,
    TimeTriggeredPlan,
)
from unified_planning.plans.planning_scheduling_plan import TimedInstance
from typing import (
    AbstractSet,
    Callable,
    Dict,
    Iterable,
    List,
    NamedTuple,
    Optional,
    OrderedDict,
    Sequence,
    Set,
    Tuple,
    Union,
    cast,
)


def check_and_simplify_conditions(
    problem: AbstractProblem, action: DurativeAction, simplifier
) -> Tuple[bool, List[Tuple[TimeInterval, FNode]]]:
    """
    Simplifies conditions and if it is False (a contraddiction)
    returns False, otherwise returns True. A contradiction on an interval that might be empty
    (see :func:`~unified_planning.model.timing.is_never_empty`) does not make the action
    infeasible: it is kept as a `False` condition, satisfied only by the durations that make
    that interval empty.
    If the simplification is True (a tautology) removes all conditions at the given timing.
    If the simplification is still an AND rewrites back every "arg" of the AND
    in the conditions.
    If the simplification is not an AND sets the simplification as the only
    condition at the given timing.
    Then, the new conditions are returned as a List[Tuple[Timing, FNode]] and the user can
    decide how to use the new conditions.
    """
    # new action conditions
    nac: List[Tuple[TimeInterval, FNode]] = []
    # i = interval, lc = list condition
    for i, lc in action.conditions.items():
        # conditions (as an And FNode)
        c = problem.environment.expression_manager.And(lc)
        # conditions simplified
        cs = simplifier.simplify(c)
        if cs.is_bool_constant():
            if not cs.bool_constant_value():
                if up.model.timing.is_never_empty(i, action.duration):
                    return (
                        False,
                        [],
                    )
                nac.append((i, cs))
        else:
            if cs.is_and():
                for new_cond in cs.args:
                    nac.append((i, new_cond))
            else:
                nac.append((i, cs))
    return (True, nac)


def check_and_simplify_preconditions(
    problem: AbstractProblem, action: InstantaneousAction, simplifier
) -> Tuple[bool, List[FNode]]:
    """
    Simplifies preconditions and if it is False (a contraddiction)
    returns False, otherwise returns True.
    If the simplification is True (a tautology) removes all preconditions.
    If the simplification is still an AND rewrites back every "arg" of the AND
    in the preconditions
    If the simplification is not an AND sets the simplification as the only
    precondition.
    Then, the new preconditions are returned as a List[FNode] and the user can
    decide how to use the new preconditions.
    """
    # action preconditions
    ap = action.preconditions
    if len(ap) == 0:
        return (True, [])
    # preconditions (as an And FNode)
    p = problem.environment.expression_manager.And(ap)
    # preconditions simplified
    ps = simplifier.simplify(p)
    # new action preconditions
    nap: List[FNode] = []
    if ps.is_bool_constant():
        if not ps.bool_constant_value():
            return (False, [])
    else:
        if ps.is_and():
            nap.extend(ps.args)
        else:
            nap.append(ps)
    action._set_preconditions(nap)
    return (True, nap)


def _naming_list(subs: Dict[Expression, Expression]) -> List[str]:
    """Builds the fresh-name suffix for a grounded action from its substitution map. Kept as
    a separate call (instead of at the very top of `create_action_with_given_subs`) so it, and
    the `FNode.__repr__` call `str(value)` triggers, are only paid for an accepted candidate,
    not for one rejected by the early feasibility check below."""
    naming_list = []
    for param, value in subs.items():
        assert isinstance(param, Parameter)
        assert isinstance(value, FNode)
        naming_list.append(str(value))
    return naming_list


def _substitute_and_simplify_preconditions(
    preconditions: List[FNode],
    subs: Dict[Expression, Expression],
    simplifier,
    em,
) -> Optional[List[FNode]]:
    """Substitutes `subs` into `preconditions` and simplifies their conjunction, returning
    the resulting precondition list, or `None` if the conjunction simplifies to a
    contradiction (the grounding is infeasible).

    Used by `create_action_with_given_subs` to test feasibility *before* cloning the action,
    building its name or rebuilding its effects -- all of which are wasted work for a
    candidate that gets rejected here anyway -- and, on the accepted path, to compute the
    action's final preconditions directly instead of substituting them once (raw) and then
    simplifying them a second time via `check_and_simplify_preconditions`.
    """
    if not preconditions:
        return []
    substituted = [p.substitute(subs) for p in preconditions]
    ps = simplifier.simplify(em.And(substituted))
    if ps.is_bool_constant():
        return [] if ps.bool_constant_value() else None
    if ps.is_and():
        return list(ps.args)
    return [ps]


def create_effect_with_given_subs(
    problem: Problem,
    old_effect: Effect,
    simplifier,
    subs: Dict[Expression, Expression],
) -> Optional[Effect]:
    em = problem.environment.expression_manager
    new_fluent = old_effect.fluent.substitute(subs)
    if new_fluent.is_fluent_exp():
        new_fluent = em.FluentExp(
            new_fluent.fluent(),
            tuple(simplifier.simplify(a) for a in new_fluent.args),
        )
    new_value = simplifier.simplify(old_effect.value.substitute(subs))
    new_condition = simplifier.simplify(old_effect.condition.substitute(subs))
    if new_condition == em.FALSE():
        return None
    else:
        return Effect(
            new_fluent, new_value, new_condition, old_effect.kind, old_effect.forall
        )


def create_action_with_given_subs(
    problem: Problem,
    old_action: Action,
    simplifier,
    subs: Dict[Expression, Expression],
) -> Optional[Action]:
    """
    This method is used to instantiate the actions parameters to a constant.

    ``old_action`` is cloned first (preserving its exact subclass and any subclass-only
    data, e.g. a :class:`~unified_planning.model.contingent.SensingAction`'s
    ``observed_fluents``), then its preconditions/conditions, effects, and (for a `DurativeAction`)
    duration and continuous effects are rebuilt on the clone through the given substitution.

    When ``subs`` is empty (``old_action`` has no parameters), the action keeps its
    original name instead of going through :func:`get_fresh_name`: since ``old_action``
    is still registered in ``problem`` under that name, `get_fresh_name` would otherwise
    treat it as colliding with itself and rename it needlessly.

    For an `InstantaneousAction`, feasibility is checked *before* any of the above: its
    preconditions are substituted and simplified first, and if that simplifies to a
    contradiction, `None` is returned immediately without cloning the action, computing its
    name, or rebuilding its effects -- all of which would otherwise be wasted work for a
    candidate that gets rejected anyway. (This does not extend to `DurativeAction` yet: its
    conditions are de-duplicated per timing interval by `add_condition` on the way in, so an
    early check over the raw substituted list is not guaranteed to see the same argument
    multiset as the current post-clone path when substitution collapses two distinct lifted
    conditions into one.)
    """
    em = problem.environment.expression_manager
    c_subs = cast(Dict[Parameter, FNode], subs)
    if isinstance(old_action, InstantaneousAction):
        new_preconditions = _substitute_and_simplify_preconditions(
            old_action.preconditions, subs, simplifier, em
        )
        if new_preconditions is None:
            return None
        naming_list = _naming_list(subs)
        new_action: InstantaneousAction
        if type(old_action) is InstantaneousAction:
            # Cloned without effects: they would only be immediately discarded and rebuilt
            # below from old_action's (not new_action's) effects, so cloning them first via
            # the generic clone() would be pure waste -- see _clone_without_effects's docstring.
            new_action = old_action._clone_without_effects()
        else:
            # Any InstantaneousAction *subclass* (SensingAction, InstantaneousMotionAction,
            # or any future one) falls back to a full clone() + clear_effects() instead.
            new_action = cast(InstantaneousAction, old_action.clone())
            new_action.clear_effects()
        new_action.name = (
            old_action.name
            if not subs
            else get_fresh_name(problem, old_action.name, naming_list)
        )
        new_action._parameters = OrderedDict()
        if isinstance(new_action, SensingAction):
            # observed_fluents is SensingAction-only, so create_effect_with_given_subs
            # (which only knows about preconditions/effects) can't substitute it; do it here.
            new_action._observed_fluents = [
                f.substitute(subs) for f in new_action.observed_fluents
            ]
        new_action._set_preconditions(new_preconditions)

        old_effects = old_action.effects
        old_simulated_effect = old_action.simulated_effect
        for e in old_effects:
            new_effect = create_effect_with_given_subs(problem, e, simplifier, subs)
            if new_effect is not None:
                # We try to add the new effect, but a compiler might generate conflicting effects,
                # so the action is just considered invalid
                try:
                    new_action._add_effect_instance(new_effect)
                except UPConflictingEffectsException:
                    return None
        if old_simulated_effect is not None:
            new_fluents = []
            for f in old_simulated_effect.fluents:
                new_fluents.append(f.substitute(subs))

            def fun(_problem, _state, _):
                assert old_simulated_effect is not None
                return old_simulated_effect.function(_problem, _state, c_subs)

            # this rebuilds a simulated effect the user already defined (and got
            # warned about), so the deprecation warning is silenced here
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                new_simulated_effect = SimulatedEffect(new_fluents, fun)
            # We try to add the new simulated effect, but a compiler might generate conflicting effects,
            # so the action is just considered invalid
            try:
                new_action.set_simulated_effect(new_simulated_effect)
            except UPConflictingEffectsException:
                return None
        return new_action
    elif isinstance(old_action, DurativeAction):
        naming_list = _naming_list(subs)
        new_durative_action = cast(DurativeAction, old_action.clone())
        new_durative_action.name = (
            old_action.name
            if not subs
            else get_fresh_name(problem, old_action.name, naming_list)
        )
        new_durative_action._parameters = OrderedDict()
        old_duration = new_durative_action.duration
        new_duration = DurationInterval(
            simplifier.simplify(old_duration.lower.substitute(subs)),
            simplifier.simplify(old_duration.upper.substitute(subs)),
            old_duration.is_left_open(),
            old_duration.is_right_open(),
        )
        try:
            new_durative_action.set_duration_constraint(new_duration)
        except UPProblemDefinitionError:
            # the simplified interval is empty or admits no positive duration, so this
            # grounding can never be applied
            return None

        old_conditions = {
            i: list(cl) for i, cl in new_durative_action.conditions.items()
        }
        new_durative_action.clear_conditions()
        for i, cl in old_conditions.items():
            for c in cl:
                new_durative_action.add_condition(i, c.substitute(subs))

        old_effects_by_timing = {
            t: list(el) for t, el in new_durative_action.effects.items()
        }
        old_simulated_effects = dict(new_durative_action.simulated_effects)
        old_continuous_effects = {
            i: list(el) for i, el in new_durative_action.continuous_effects.items()
        }
        new_durative_action.clear_effects()
        new_durative_action.clear_continuous_effects()
        for t, effects_list in old_effects_by_timing.items():
            for e in effects_list:
                new_effect = create_effect_with_given_subs(problem, e, simplifier, subs)
                if new_effect is not None:
                    # We try to add the new effect, but a compiler might generate conflicting effects,
                    # so the action is just considered invalid
                    try:
                        new_durative_action._add_effect_instance(t, new_effect)
                    except UPConflictingEffectsException:
                        return None
        for i, ce_list in old_continuous_effects.items():
            for ce in ce_list:
                new_continuous_effect = create_effect_with_given_subs(
                    problem, ce, simplifier, subs
                )
                if new_continuous_effect is not None:
                    new_durative_action._add_continuous_effect_instance(
                        i, new_continuous_effect
                    )
        for t, old_se in old_simulated_effects.items():
            new_fluents = []
            for f in old_se.fluents:
                new_fluents.append(f.substitute(subs))

            # _inner_simulated_effect bound as a default: the closure outlives the
            # iteration, so capturing the loop variable would make every timing call
            # the last one's function.
            def durative_fun(_problem, _state, _, _inner_simulated_effect=old_se):
                return _inner_simulated_effect.function(_problem, _state, c_subs)

            # this rebuilds a simulated effect the user already defined (and got
            # warned about), so the deprecation warning is silenced here
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                new_simulated_effect = SimulatedEffect(new_fluents, durative_fun)
            # We try to add the new simulated effect, but a compiler might generate conflicting effects,
            # so the action is just considered invalid
            try:
                new_durative_action.set_simulated_effect(t, new_simulated_effect)
            except UPConflictingEffectsException:
                return None
        is_feasible, new_conditions = check_and_simplify_conditions(
            problem, new_durative_action, simplifier
        )
        if not is_feasible:
            return None
        new_durative_action.clear_conditions()
        for interval, c in new_conditions:
            new_durative_action.add_condition(interval, c)
        return new_durative_action
    else:
        raise NotImplementedError


def get_fresh_name(
    problem: AbstractProblem,
    original_name: str,
    parameters_names: Sequence[str] = tuple(),
    trailing_info: Optional[str] = None,
) -> str:
    """This method returns a fresh name for the problem, given a name and an iterable of names in input."""
    name_list = [original_name]
    name_list.extend(parameters_names)
    if trailing_info:
        name_list.append(trailing_info)
    new_name = "_".join(name_list)
    base_name = new_name
    count = 0
    while problem.has_name(new_name):
        new_name = f"{base_name}_{str(count)}"
        count += 1
    return new_name


def get_fresh_parameter_name(action: Action, name: str):
    """This method returns a fresh name for a parameter in the action, given a name and the action"""
    name_list: List[str] = []
    for p in action.parameters:
        name_list.append(p.name)
    count = 0
    new_name = name
    while new_name in name_list:
        new_name = f"{name}_{str(count)}"
        count += 1
    return new_name


def lift_action_instance(
    action_instance: ActionInstance,
    map: Dict["up.model.Action", Tuple["up.model.Action", List["up.model.FNode"]]],
) -> ActionInstance:
    """ "map" is a map from every action in the "grounded_problem" to the tuple
    (original_action, parameters).

    Where the grounded action is obtained by grounding
    the "original_action" with the specific "parameters"."""
    lifted_action, parameters = map[action_instance.action]
    return ActionInstance(lifted_action, tuple(parameters))


def replace_action(
    action_instance: ActionInstance,
    map: Dict["up.model.Action", Optional["up.model.Action"]],
) -> Optional[ActionInstance]:
    try:
        replaced_action = map[action_instance.action]
    except KeyError:
        raise UPUsageError(
            "The Action of the given ActionInstance does not have a valid replacement."
        )
    if replaced_action is not None:
        return ActionInstance(
            replaced_action,
            action_instance.actual_parameters,
            action_instance.agent,
            action_instance.motion_paths,
        )
    else:
        return None


def add_invariant_condition_apply_function_to_problem_expressions(
    original_problem: Problem,
    new_problem: Problem,
    condition: Optional[FNode] = None,
    function: Optional[Callable[[FNode], FNode]] = None,
) -> Dict[Action, Optional[Action]]:
    """
    This function takes the original problem, the new problem and adds to the new problem
    all the fields that involve an expression, applying the given function (the identity if it is None)
    to all expressions in the problem and adding the condition as an invariant for the whole problem;
    adding it as a final goal and as a precondition for every action. For the temporal case,
    whenever there is the possibility that a point in time is relevant, the condition is also added there.

    NOTE: The new_problem field will be modified!

    :param original_problem: The Problem acting as a base that will be modified in the new problem.
    :param new_problem: The problem created from the original problem; outside of this function the name,
        the fluents and the objects must be manually added.
    :param condition: Optionally, the condition to add in every relevant point of the Problem, making
        it de-facto an invariant.
    :param function: Optionally, the function that will be called and that creates every expression of the
        new problem.
    :return: The mapping from the actions of the new problem to the actions of the original problem;
        every action is mapped to the action it was generated from.
    """
    env = new_problem.environment
    em = env.expression_manager
    if condition is None:
        condition = em.TRUE()
    assert condition is not None
    if function is None:
        function = lambda x: x
    new_to_old: Dict[Action, Optional[Action]] = {}

    for constraint in original_problem.trajectory_constraints:
        new_problem.add_trajectory_constraint(function(constraint))

    for original_action in original_problem.actions:
        params = OrderedDict(((p.name, p.type) for p in original_action.parameters))
        if isinstance(original_action, InstantaneousAction):
            new_action: Union[InstantaneousAction, DurativeAction] = (
                InstantaneousAction(original_action.name, params, env)
            )
            assert isinstance(new_action, InstantaneousAction)
            new_cond = em.And(
                *map(function, original_action.preconditions), condition
            ).simplify()
            if new_cond.is_false():
                continue
            elif new_cond.is_and():
                for arg in new_cond.args:
                    new_action.add_precondition(arg)
            else:
                new_action.add_precondition(new_cond)
            for effect in original_action.effects:
                new_action._add_effect_instance(
                    _apply_function_to_effect(effect, function)
                )
        elif isinstance(original_action, DurativeAction):
            new_action = DurativeAction(original_action.name, params, env)
            assert isinstance(new_action, DurativeAction)
            old_duration = original_action.duration
            new_duration = DurationInterval(
                function(old_duration.lower),
                function(old_duration.upper),
                old_duration.is_left_open(),
                old_duration.is_right_open(),
            )
            new_action.set_duration_constraint(new_duration)
            for interval, cond_list in original_action.conditions.items():
                new_cond = em.And(*map(function, cond_list), condition).simplify()
                if new_cond.is_false():
                    continue
                elif new_cond.is_and():
                    for arg in new_cond.args:
                        new_action.add_condition(interval, arg)
                else:
                    new_action.add_condition(interval, new_cond)
            for timing, effects in original_action.effects.items():
                for effect in effects:
                    new_action._add_effect_instance(
                        timing, _apply_function_to_effect(effect, function)
                    )
                interval = TimePointInterval(timing)
                if interval not in new_action.conditions:
                    new_action.add_condition(interval, condition)
        else:
            raise NotImplementedError
        new_problem.add_action(new_action)
        new_to_old[new_action] = original_action

    for interval, goal_list in original_problem.timed_goals.items():
        new_goal = em.And(*map(function, goal_list), condition).simplify()
        if new_goal.is_and():
            for arg in new_goal.args:
                new_problem.add_timed_goal(interval, arg)
        else:
            new_problem.add_timed_goal(interval, new_goal)
    for timing, effects in original_problem.timed_effects.items():
        for effect in effects:
            new_problem._add_effect_instance(
                timing, _apply_function_to_effect(effect, function)
            )
        interval = TimePointInterval(timing)
        if interval not in new_problem.timed_goals:
            new_problem.add_timed_goal(interval, condition)

    new_goal = em.And(*map(function, original_problem.goals), condition).simplify()
    if new_goal.is_and():
        for arg in new_goal.args:
            new_problem.add_goal(arg)
    else:
        new_problem.add_goal(new_goal)

    for qm in original_problem.quality_metrics:
        if qm.is_minimize_action_costs():
            assert isinstance(qm, MinimizeActionCosts)
            new_costs: Dict["up.model.Action", "up.model.Expression"] = {}
            for new_a, old_a in new_to_old.items():
                if old_a is None:
                    continue
                cost = qm.get_action_cost(old_a)
                if cost is not None:
                    cost = function(cost)
                    new_costs[new_a] = cost
            new_qm: PlanQualityMetric = MinimizeActionCosts(
                new_costs, environment=new_problem.environment
            )
        elif qm.is_minimize_expression_on_final_state():
            assert isinstance(qm, MinimizeExpressionOnFinalState)
            new_qm = MinimizeExpressionOnFinalState(
                function(qm.expression), environment=new_problem.environment
            )
        elif qm.is_maximize_expression_on_final_state():
            assert isinstance(qm, MaximizeExpressionOnFinalState)
            new_qm = MaximizeExpressionOnFinalState(
                function(qm.expression), environment=new_problem.environment
            )
        elif qm.is_oversubscription():
            assert isinstance(qm, Oversubscription)
            new_goals: Dict[BoolExpression, NumericConstant] = {}
            for goal, gain in qm.goals.items():
                new_goal = function(em.And(goal, condition).simplify())
                new_goals[new_goal] = (
                    cast(Union[int, Fraction], new_goals.get(new_goal, 0)) + gain
                )
            new_qm = Oversubscription(new_goals, environment=new_problem.environment)
        elif qm.is_temporal_oversubscription():
            assert isinstance(qm, TemporalOversubscription)
            new_temporal_goals: Dict[
                Tuple["up.model.timing.TimeInterval", "up.model.BoolExpression"],
                NumericConstant,
            ] = {}
            for (interval, goal), gain in qm.goals.items():
                new_goal = function(em.And(goal, condition).simplify())
                new_temporal_goals[(interval, new_goal)] = (
                    cast(
                        Union[int, Fraction],
                        new_temporal_goals.get((interval, new_goal), 0),
                    )
                    + gain
                )
            new_qm = TemporalOversubscription(
                new_temporal_goals, environment=new_problem.environment
            )
        else:
            new_qm = qm
        new_problem.add_quality_metric(new_qm)

    for fluent, value in original_problem.initial_values.items():
        new_problem.set_initial_value(function(fluent), function(value))

    return new_to_old


def _apply_function_to_effect(
    effect: Effect, function: Callable[[FNode], FNode]
) -> Effect:
    auto_promote = effect.environment.expression_manager.auto_promote
    return Effect(
        function(effect.fluent),
        function(effect.value),
        function(effect.condition),
        effect.kind,
        tuple((exp.variable() for exp in auto_promote(effect.forall))),
    )


def updated_minimize_action_costs(
    quality_metric: PlanQualityMetric,
    new_to_old: Union[Dict[Action, Action], Dict[Action, Optional[Action]]],
    environment: Environment,
):
    """
    This method takes a `MinimizeActionCosts` `PlanQualityMetric`, a mapping from the new
    action introduced by the compiler to the old action of the problem (None if the
    new action) does not have a counterpart in the original problem) and returns the
    updated equivalent metric for the new problem. This simply changes the costs keys
    and does not alter the cost expression, so it does not cover use-cases like grounding.

    The original metric's `default` is carried over unchanged to the returned metric. Actions
    with no original counterpart (mapped to `None` in `new_to_old`) always get cost `0`, not the
    default: they are compiler-introduced bookkeeping actions (e.g. the fake actions
    `DisjunctiveConditionsRemover` adds to encode a disjunctive goal) that every valid compiled
    plan must apply, so giving them a non-zero cost would change the compiled problem's optimum.

    :param quality_metric: The `MinimizeActionCosts`metric to update.
    :param new_to_old: The action's mapping from the compiled problem to the original problem.
    :param environment: The environment of the new problem (therefore, also of the new actions).
    """
    assert isinstance(quality_metric, MinimizeActionCosts)
    new_costs: Dict["up.model.Action", "up.model.Expression"] = {}
    for new_act, old_act in new_to_old.items():
        if old_act is not None:
            new_cost = quality_metric.get_action_cost(old_act)
            if new_cost is not None:
                new_costs[new_act] = new_cost
        else:
            new_costs[new_act] = environment.expression_manager.Int(0)
    return MinimizeActionCosts(
        new_costs, default=quality_metric.default, environment=environment
    )


def remove_fluents(problem: Problem, fluents: Set[Fluent]) -> None:
    """
    Removes the given `fluents` from the given `problem`, together with their
    default values and all their `initial values`.

    This is meant to be used by a compiler on a problem it owns (typically a
    clone of the original one).

    :param problem: The `Problem` to remove the `fluents` from; modified in place.
    :param fluents: The `fluents` to remove; must all belong to the given `problem`.
    """
    for fluent in fluents:
        problem._remove_fluent(fluent)
        problem._fluents_defaults.pop(fluent, None)
    problem._initial_value = {
        fluent_exp: value
        for fluent_exp, value in problem._initial_value.items()
        if fluent_exp.fluent() not in fluents
    }


def split_all_ands(exp_list: List[FNode]) -> List[FNode]:
    """
    Helper function. Takes in input a List of FNodes and returns a list of FNodes that do not contain any AND operator as the first operator.

    :param exp_list: The List of FNodes that we want to remove AND operators from.
    :return: A list of FNodes not containing AND as the first operators such that AND(e for e in in_exp_list) is equivalent to AND(e for e in returned_list).
    """
    end_list = []
    start_list = exp_list.copy()
    while len(start_list) > 0:
        temp_list = []
        for exp in start_list:
            if exp.is_and():
                for sub_exp in exp.args:
                    temp_list.append(sub_exp)
            else:
                end_list.append(exp)
        start_list = temp_list
    return end_list


def activity_to_durative_action(activity: Activity) -> DurativeAction:
    """
    Returns a durative action with the name, duration, conditions and effects of the
    given activity, where the timepoints of the activity become the start and the end of
    the action.

    :param activity: The parameterless activity to convert.
    :return: The new durative action, in the environment of the activity.
    :raises UPProblemDefinitionError: If the activity refers to the timepoints of another
        activity, or if its duration admits no value strictly greater than 0.
    """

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


class ActivityActions:
    """The durative actions that stand for the activities of a
    :class:`~unified_planning.model.planning_scheduling.PlanningSchedulingProblem` in a
    temporal :class:`~unified_planning.model.Problem`, built by
    :func:`activities_as_actions`.

    Each activity becomes the durative action of :func:`activity_to_durative_action`, and
    the new boolean fluent ``present_<activity>`` holds once it has started: the action
    requires it false at its start and sets it there, so it occurs at most once. A mandatory
    activity has its fluent as a goal.
    """

    def __init__(self, action_of: Dict[str, DurativeAction], present: Dict[str, FNode]):
        self._action_of = action_of
        self._present = present

    @property
    def action_of(self) -> Dict[str, DurativeAction]:
        """The action of each activity, by the name of the activity."""
        return self._action_of

    @property
    def present(self) -> Dict[str, FNode]:
        """The fluent expression that holds once each activity has started, by the name of
        the activity."""
        return self._present

    def to_planning_scheduling_plan(
        self,
        problem: PlanningSchedulingProblem,
        plan: Plan,
        ignored: AbstractSet[str] = frozenset(),
    ) -> PlanningSchedulingPlan:
        """Returns the :class:`~unified_planning.plans.PlanningSchedulingPlan` of `problem`
        that the time-triggered `plan` of the temporal problem stands for: each instance of
        the action of an activity becomes an instance of the activity, and the instances of
        the actions named in `ignored` are dropped."""
        assert isinstance(plan, TimeTriggeredPlan)
        timed_instances: List[TimedInstance] = []
        for start, action_instance, duration in plan.timed_actions:
            # by name: the hash of an action depends on its conditions and effects, which
            # may change after the action is created
            name = action_instance.action.name
            if name in ignored:
                continue
            if name in self._action_of:
                activity = problem.get_activity(name)
                timed_instances.append((start, ActivityInstance(activity), duration))
            else:
                timed_instances.append((start, action_instance, duration))
        return PlanningSchedulingPlan(timed_instances, plan.environment)


def activities_as_actions(
    problem: PlanningSchedulingProblem, name: Optional[str] = None
) -> Tuple[Problem, ActivityActions]:
    """
    Returns a temporal :class:`~unified_planning.model.Problem` with everything `problem`
    has but its activities, constraints and quality metrics, plus one durative action per
    activity, the fluents ``present_<activity>`` and the goals of the mandatory activities,
    as described in :class:`ActivityActions`. The actions of `problem` are shared, not
    cloned.

    The constraints are left out: :func:`timepoint_constraints` reads them. So are the
    quality metrics, since a caller adding actions of its own must map their costs too.

    :param problem: The problem whose activities are converted.
    :param name: The name of the new problem; by default, the name of `problem`.
    :return: The new problem, and the actions and presence fluents of the activities.
    :raises UPUnsupportedProblemTypeError: If an activity has parameters.
    """
    env = problem.environment
    em = env.expression_manager
    new_problem = Problem(problem.name if name is None else name, env)
    Problem._clone_to_without_actions_and_metrics(problem, new_problem)
    for action in problem.actions:
        new_problem.add_action(action)
    action_of: Dict[str, DurativeAction] = {}
    present: Dict[str, FNode] = {}
    for activity in problem.activities:
        if len(activity.parameters) > 0:
            raise UPUnsupportedProblemTypeError(
                f"The activity {activity.name} has parameters, which are not supported."
            )
        action = activity_to_durative_action(activity)
        new_problem.add_action(action)
        action_of[activity.name] = action
    for activity in problem.activities:
        fluent = Fluent(
            get_fresh_name(new_problem, f"present_{activity.name}"),
            env.type_manager.BoolType(),
            environment=env,
        )
        new_problem.add_fluent(fluent, default_initial_value=False)
        present_exp = em.FluentExp(fluent)
        present[activity.name] = present_exp
        action = action_of[activity.name]
        action.add_condition(StartTiming(), em.Not(present_exp))
        action.add_effect(StartTiming(), present_exp, True)
        if not activity.optional:
            new_problem.add_goal(present_exp)
    return new_problem, ActivityActions(action_of, present)


class ActivityTimepoint(NamedTuple):
    """A timepoint of an activity, or of the plan if `activity` is None (then `kind` is
    GLOBAL_START or GLOBAL_END)."""

    activity: Optional[Activity]
    kind: TimepointKind


GLOBAL_START_TIMEPOINT = ActivityTimepoint(None, TimepointKind.GLOBAL_START)
GLOBAL_END_TIMEPOINT = ActivityTimepoint(None, TimepointKind.GLOBAL_END)


class TimepointBound(NamedTuple):
    """The bound ``p + k <= q``, or ``p + k < q`` if `strict`."""

    p: ActivityTimepoint
    k: Fraction
    q: ActivityTimepoint
    strict: bool


class TimepointComparison(NamedTuple):
    """A conjunct of a constraint that compares two timepoints. It holds when each of its
    `bounds` holds (two for an equality, one otherwise), and is enforced only when every
    activity of `scope` is present."""

    constraint: FNode  # the constraint the conjunct comes from
    atom: FNode  # the conjunct, with the presences and the static fluents rewritten
    bounds: List[TimepointBound]
    scope: List[Activity]


def timepoint_constraints(
    problem: PlanningSchedulingProblem, present: Dict[str, FNode]
) -> List[Union[FNode, TimepointComparison]]:
    """
    Splits the constraints of `problem` (:meth:`all_constraints`) into goals over the
    presences and comparisons between timepoints, in the order of the constraints.

    In a constraint and its scope, the presence of each activity becomes the fluent
    `present[name]` and each static fluent its initial value. The elements of the scope
    that become true are dropped; if one becomes false, the constraint is never enforced and
    is dropped. The constraint is then split into its conjuncts: one without timepoints
    becomes the goal ``Implies(And(scope), conjunct)``, and one with timepoints a
    :class:`TimepointComparison`. A comparison whose bounds all hold in every plan
    (``p + k <= GLOBAL_END`` with ``k <= 0``) is dropped.

    :param problem: The problem whose constraints are split.
    :param present: The fluent expression of the presence of each activity, by name, as in
        :attr:`ActivityActions.present`.
    :return: The goals and the comparisons.
    :raises UPUnsupportedProblemTypeError: If a conjunct with timepoints is not a
        comparison ``<=``, ``<`` or ``==`` (possibly negated) between two timepoints, each
        plus a constant, if it is scoped by something else than the presence of an
        activity, or if it bounds the end of the plan from below.
    :raises UPProblemDefinitionError: If a constraint mentions a fluent that is not static,
        or a static fluent without an initial value.
    """
    em = problem.environment.expression_manager
    simplifier = problem.environment.simplifier
    rewriter = _ConstraintRewriter(problem, present)
    activity_of_present = {
        fluent_exp: problem.get_activity(name) for name, fluent_exp in present.items()
    }
    result: List[Union[FNode, TimepointComparison]] = []
    for constraint, scope in problem.all_constraints():
        guard: List[FNode] = []  # the elements of the scope that are not always true
        for element in scope:
            rewritten = simplifier.simplify(rewriter.rewrite(element))
            if rewritten.is_false():
                break  # the constraint is never enforced
            if not rewritten.is_true():
                guard.append(rewritten)
        else:
            body = simplifier.simplify(rewriter.rewrite(constraint))
            for conjunct in body.args if body.is_and() else (body,):
                if conjunct.is_true():
                    continue
                if not _has_timepoints(conjunct):
                    result.append(em.Implies(em.And(guard), conjunct))
                    continue
                parser = _ComparisonParser(problem, constraint)
                scope_activities: List[Activity] = []
                for element in guard:
                    activity = activity_of_present.get(element)
                    if activity is None:
                        raise parser.unsupported(
                            f"its scope element {element} is not the presence of an "
                            "activity"
                        )
                    scope_activities.append(activity)
                bounds = parser.bounds(conjunct)
                if bounds:
                    result.append(
                        TimepointComparison(
                            constraint, conjunct, bounds, scope_activities
                        )
                    )
    return result


class _ComparisonParser:
    """Reads the bounds of a conjunct that compares two timepoints."""

    def __init__(self, problem: PlanningSchedulingProblem, constraint: FNode):
        self._problem = problem
        self._constraint = constraint

    def unsupported(self, reason: str) -> UPUnsupportedProblemTypeError:
        return UPUnsupportedProblemTypeError(
            f"The constraint {self._constraint} is not supported: {reason}."
        )

    def bounds(self, atom: FNode) -> List[TimepointBound]:
        """The bounds of `atom`, without those that hold in every plan."""
        if atom.is_equals():
            sides = [(atom.arg(0), atom.arg(1)), (atom.arg(1), atom.arg(0))]
            strict = False
        elif atom.is_not() and (atom.arg(0).is_le() or atom.arg(0).is_lt()):
            # not (a <= b) is b < a, not (a < b) is b <= a
            inner = atom.arg(0)
            sides = [(inner.arg(1), inner.arg(0))]
            strict = inner.is_le()
        elif atom.is_le() or atom.is_lt():
            sides = [(atom.arg(0), atom.arg(1))]
            strict = atom.is_lt()
        else:
            raise self.unsupported(
                f"{atom} is not a comparison <=, < or == between two timepoints"
            )
        bounds = []
        for lhs, rhs in sides:
            p, p_offset = self._linear(lhs)
            q, q_offset = self._linear(rhs)
            k = p_offset - q_offset
            if q == GLOBAL_END_TIMEPOINT:
                if k < 0 or (k == 0 and not strict):
                    continue  # every timepoint is at most the end of the plan
                raise self.unsupported(f"{atom} bounds the end of the plan from below")
            bounds.append(TimepointBound(p, k, q, strict))
        return bounds

    def _linear(self, side: FNode) -> Tuple[ActivityTimepoint, Fraction]:
        """Returns the timepoint and the constant offset of a side of a comparison."""
        point: Optional[ActivityTimepoint] = None
        offset = Fraction(0)
        terms: List[Tuple[FNode, int]] = [(side, 1)]
        while terms:
            term, sign = terms.pop()
            if term.is_plus():
                terms.extend((a, sign) for a in term.args)
            elif term.is_minus():
                terms.append((term.arg(0), sign))
                terms.append((term.arg(1), -sign))
            elif term.is_int_constant() or term.is_real_constant():
                offset += sign * Fraction(term.constant_value())
            elif term.is_timing_exp():
                if point is not None or sign < 0:
                    raise self.unsupported(f"{side} is not a timepoint plus a constant")
                timing = term.timing()
                up_timepoint = timing.timepoint
                if up_timepoint.kind == TimepointKind.GLOBAL_START:
                    point = GLOBAL_START_TIMEPOINT
                elif up_timepoint.kind == TimepointKind.GLOBAL_END:
                    point = GLOBAL_END_TIMEPOINT
                else:
                    assert up_timepoint.container is not None
                    point = ActivityTimepoint(
                        self._problem.get_activity(up_timepoint.container),
                        up_timepoint.kind,
                    )
                offset += sign * Fraction(timing.delay)
            else:
                raise self.unsupported(f"{side} is not a timepoint plus a constant")
        return (GLOBAL_START_TIMEPOINT if point is None else point), offset


class _ConstraintRewriter(IdentityDagWalker):
    """Replaces the presence of each activity by its fluent and each static fluent by its
    initial value; timepoints are left unchanged."""

    def __init__(self, problem: PlanningSchedulingProblem, present: Dict[str, FNode]):
        IdentityDagWalker.__init__(self, problem.environment)
        self._problem = problem
        self._present = present
        self._static_fluents: Set["up.model.Fluent"] = problem.get_static_fluents()

    def rewrite(self, expression: FNode) -> FNode:
        return self.walk(expression)

    def walk_present_exp(self, expression: FNode, args: List[FNode], **kwargs) -> FNode:
        return self._present[expression.presence().container]

    def walk_fluent_exp(self, expression: FNode, args: List[FNode], **kwargs) -> FNode:
        fluent = expression.fluent()
        if fluent not in self._static_fluents:
            raise UPProblemDefinitionError(
                f"The constraint mentions {expression}, but only static fluents can be "
                "used in a constraint."
            )
        value = self._problem.initial_value(self.manager.FluentExp(fluent, args))
        if value is None:
            raise UPProblemDefinitionError(
                f"The constraint mentions {expression}, which has no initial value."
            )
        return value


def _has_timepoints(expression: FNode) -> bool:
    stack = [expression]
    while stack:
        node = stack.pop()
        if node.is_timing_exp():
            return True
        stack.extend(node.args)
    return False
