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
"""This module defines the activities remover class."""

from fractions import Fraction
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

import unified_planning as up
import unified_planning.engines as engines
from unified_planning.engines.compilers.utils import (
    activity_to_durative_action,
    get_fresh_name,
    updated_minimize_action_costs,
)
from unified_planning.engines.mixins.compiler import CompilationKind, CompilerMixin
from unified_planning.engines.plan_validator import TimeTriggeredPlanValidator
from unified_planning.engines.results import CompilerResult
from unified_planning.exceptions import (
    UPProblemDefinitionError,
    UPUnsupportedProblemTypeError,
)
from unified_planning.model import (
    Action,
    DurativeAction,
    FNode,
    Fluent,
    GlobalStartTiming,
    MinimizeActionCosts,
    Problem,
    ProblemKind,
    StartTiming,
    EndTiming,
    TimepointKind,
    Timing,
)
from unified_planning.model.planning_scheduling import PlanningSchedulingProblem
from unified_planning.model.scheduling import Activity
from unified_planning.model.walkers.identitydag import IdentityDagWalker
from unified_planning.plans import (
    ActivityInstance,
    Plan,
    PlanningSchedulingPlan,
    TimeTriggeredPlan,
)
from unified_planning.plans.planning_scheduling_plan import TimedInstance


class ActivitiesRemover(engines.engine.Engine, CompilerMixin):
    """
    Activities remover class: this class offers the capability to transform a
    :class:`~unified_planning.model.planning_scheduling.PlanningSchedulingProblem` into a
    temporal :class:`~unified_planning.model.Problem` without activities.
    This capability is offered by the :meth:`~unified_planning.engines.compilers.ActivitiesRemover.compile`
    method, that returns a :class:`~unified_planning.engines.CompilerResult` in which the
    :meth:`problem <unified_planning.engines.CompilerResult.problem>` field is the compiled
    Problem, and whose plans are mapped back to a
    :class:`~unified_planning.plans.PlanningSchedulingPlan`.

    Every activity becomes a durative action, which occurs at most once thanks to a new
    boolean fluent that holds once the activity has started, i.e. once it is present.
    A mandatory activity must be present in the goal. The elements of a scope without
    timepoints and presences are evaluated: one that is false disables the constraint. A
    constraint is then split into its conjuncts:

    * a conjunct without timepoints is a goal over the presences, guarded by the scope;
    * a conjunct ``p + k <= q``, ``p + k < q`` or ``p + k == q``, with ``p`` and ``q``
      timepoints of activities or of the plan and ``k`` a constant, is enforced with new
      boolean fluents, each set at a timepoint and required at a later one. An offset from
      a timepoint of an activity is measured by a new timer action: for a lower bound
      ``p + k <= q``, a timer of duration ``k`` starts after ``p`` and ends before ``q``;
      for a deadline ``q <= p + k``, a timer of duration at most ``k`` starts before ``p``
      and ends after ``q``. The actions of the activities thus only have conditions and
      effects at their start and end. The scope may only contain the presences of the
      activities of ``p`` and ``q``, under which the encoding already holds vacuously.

    The compilation is sound but not complete. As a condition does not see the effects at
    the same instant, every step from a fluent being set to it being required takes some
    time. Without an epsilon, a bound ``<=`` from a timepoint of an activity, or a release
    date, is enforced as ``<``, and equalities are rejected. When the problem has an
    epsilon, every such step takes at least epsilon in the plans that respect it, so the
    timers are shortened or lengthened by the steps they contain and most bounds, and the
    equalities, become exact; the plans meeting a bound with an offset close to epsilon may
    still be lost, and so may those with an event less than epsilon away from a timer's or
    a timed effect's events, or with an activity anchoring a deadline at time 0.
    A disjunction, a scope naming a third activity and the end of the plan, except in
    ``p <= GLOBAL_END``, are not supported, nor is a strict deadline from the start of the
    plan without an epsilon.

    This `Compiler` supports only the `ACTIVITIES_REMOVING`
    :class:`~unified_planning.engines.CompilationKind`.
    """

    def __init__(self):
        engines.engine.Engine.__init__(self)
        CompilerMixin.__init__(self, CompilationKind.ACTIVITIES_REMOVING)

    @property
    def name(self):
        return "activities_remover"

    @staticmethod
    def supported_kind() -> ProblemKind:
        supported_kind = TimeTriggeredPlanValidator.supported_kind()
        supported_kind.set_problem_class("PLANNING_SCHEDULING")
        supported_kind.set_scheduling("OPTIONAL_ACTIVITIES")
        supported_kind.set_scheduling("SCOPED_CONSTRAINTS")
        return supported_kind

    @staticmethod
    def supports(problem_kind):
        return problem_kind <= ActivitiesRemover.supported_kind()

    @staticmethod
    def supports_compilation(compilation_kind: CompilationKind) -> bool:
        return compilation_kind == CompilationKind.ACTIVITIES_REMOVING

    @staticmethod
    def resulting_problem_kind(
        problem_kind: ProblemKind, compilation_kind: Optional[CompilationKind] = None
    ) -> ProblemKind:
        new_kind = problem_kind.clone()
        if new_kind.has_planning_scheduling():
            new_kind.unset_problem_class("PLANNING_SCHEDULING")
            new_kind.set_problem_class("ACTION_BASED")
            new_kind.unset_scheduling("OPTIONAL_ACTIVITIES")
            new_kind.unset_scheduling("SCOPED_CONSTRAINTS")
            new_kind.set_time("TIMED_EFFECTS")
            new_kind.set_time("DURATION_INEQUALITIES")
            new_kind.set_expression_duration("INT_TYPE_DURATIONS")
            new_kind.set_expression_duration("REAL_TYPE_DURATIONS")
            new_kind.set_conditions_kind("NEGATIVE_CONDITIONS")
            new_kind.set_conditions_kind("DISJUNCTIVE_CONDITIONS")
        return new_kind

    def _compile(
        self,
        problem: "up.model.AbstractProblem",
        compilation_kind: "up.engines.CompilationKind",
    ) -> CompilerResult:
        """
        Takes a :class:`~unified_planning.model.planning_scheduling.PlanningSchedulingProblem`
        and the wanted :class:`~unified_planning.engines.CompilationKind` and returns a
        :class:`~unified_planning.engines.results.CompilerResult` where the
        :meth:`problem<unified_planning.engines.results.CompilerResult.problem>` field is a
        temporal `Problem` without activities.

        :param problem: The instance of the `PlanningSchedulingProblem` to compile.
        :param compilation_kind: The :class:`~unified_planning.engines.CompilationKind` that
            must be applied on the given problem; only
            :class:`~unified_planning.engines.CompilationKind.ACTIVITIES_REMOVING` is
            supported by this compiler.
        :return: The resulting :class:`~unified_planning.engines.results.CompilerResult`.
        :raises UPUnsupportedProblemTypeError: If a constraint is outside the supported
            fragment.
        """
        assert isinstance(problem, PlanningSchedulingProblem)
        env = problem.environment
        new_problem = Problem(f"{problem.name}_{self.name}", env)
        Problem._clone_to_without_actions_and_metrics(problem, new_problem)
        for action in problem.actions:
            new_problem.add_action(action)

        encoding = _Encoding(problem, new_problem)
        for constraint, scope in problem.all_constraints():
            encoding.add_constraint(constraint, scope)

        new_to_old: Dict[Action, Optional[Action]] = {a: a for a in problem.actions}
        new_to_old.update((a, None) for a in encoding.activity_actions)
        new_to_old.update((a, None) for a in encoding.timer_actions)
        for metric in problem.quality_metrics:
            if isinstance(metric, MinimizeActionCosts):
                metric = updated_minimize_action_costs(metric, new_to_old, env)
            new_problem.add_quality_metric(metric)

        # by name: the hash of an action depends on its conditions and effects, which
        # the encoding changes after the action is created
        activity_of = {
            a.name: problem.get_activity(a.name) for a in encoding.activity_actions
        }
        timers = {a.name for a in encoding.timer_actions}

        def plan_back_conversion(plan: Plan) -> Plan:
            assert isinstance(plan, TimeTriggeredPlan)
            timed_instances: List[TimedInstance] = []
            for start, action_instance, duration in plan.timed_actions:
                if action_instance.action.name in timers:
                    continue
                activity = activity_of.get(action_instance.action.name)
                if activity is None:
                    timed_instances.append((start, action_instance, duration))
                else:
                    timed_instances.append(
                        (start, ActivityInstance(activity), duration)
                    )
            return PlanningSchedulingPlan(timed_instances, plan.environment)

        return CompilerResult(
            new_problem, None, self.name, plan_back_conversion=plan_back_conversion
        )


class _Timepoint(NamedTuple):
    """A timepoint of an activity, or of the plan if `activity` is None (then `kind` is
    GLOBAL_START or GLOBAL_END)."""

    activity: Optional[Activity]
    kind: TimepointKind


_GLOBAL_START = _Timepoint(None, TimepointKind.GLOBAL_START)
_GLOBAL_END = _Timepoint(None, TimepointKind.GLOBAL_END)

# a bound to encode, or None when it holds in every plan, and whether its encoding loses no
# plan that respects the epsilon
_Bound = Tuple[Optional[Callable[[], None]], bool]


class _Encoding:
    """Builds the compiled problem: one action per activity and the encoding of the
    constraints."""

    def __init__(self, problem: PlanningSchedulingProblem, new_problem: Problem):
        self._problem = problem
        self._new_problem = new_problem
        self._em = problem.environment.expression_manager
        self._epsilon: Optional[Fraction] = (
            None if problem.epsilon is None else Fraction(problem.epsilon)
        )
        self._action_of: Dict[str, DurativeAction] = {}
        self._present: Dict[str, FNode] = {}
        self._ended: Dict[str, FNode] = {}
        self._timers: List[DurativeAction] = []
        self._count = 0  # numbers the encoded bounds
        self._constraint: Optional[FNode] = None  # the constraint being encoded
        for activity in problem.activities:
            action = activity_to_durative_action(activity)
            new_problem.add_action(action)
            self._action_of[activity.name] = action
        for activity in problem.activities:
            present = self._new_fluent(f"present_{activity.name}")
            self._present[activity.name] = present
            action = self._action_of[activity.name]
            action.add_condition(StartTiming(), self._em.Not(present))
            action.add_effect(StartTiming(), present, True)
            if not activity.optional:
                new_problem.add_goal(present)
        self._rewriter = _Rewriter(problem, self._present)

    @property
    def activity_actions(self) -> List[DurativeAction]:
        """The actions that stand for the activities."""
        return list(self._action_of.values())

    @property
    def timer_actions(self) -> List[DurativeAction]:
        """The actions that measure the offsets of the constraints."""
        return list(self._timers)

    def add_constraint(self, constraint: FNode, scope: List[FNode]):
        """Encodes the given constraint, which holds when every element of the scope holds."""
        self._constraint = constraint
        simplifier = self._problem.environment.simplifier
        kept: List[FNode] = []  # the elements of the scope that are not always true
        guard: List[FNode] = []  # the same, rewritten
        for element in scope:
            rewritten = simplifier.simplify(self._rewriter.rewrite(element))
            if rewritten.is_false():
                return  # the constraint is never enforced
            if not rewritten.is_true():
                kept.append(element)
                guard.append(rewritten)
        body = simplifier.simplify(self._rewriter.rewrite(constraint))
        for conjunct in body.args if body.is_and() else (body,):
            if conjunct.is_true():
                continue
            if not _has_timepoints(conjunct):
                self._new_problem.add_goal(
                    self._em.Implies(self._em.And(guard), conjunct)
                )
            else:
                self._add_comparison(conjunct, kept, guard)

    def _unsupported(self, reason: str) -> UPUnsupportedProblemTypeError:
        return UPUnsupportedProblemTypeError(
            f"The constraint {self._constraint} cannot be compiled: {reason}."
        )

    def _add_comparison(self, atom: FNode, scope: List[FNode], guard: List[FNode]):
        """Encodes the conjunct `atom`, which compares two timepoints."""
        if atom.is_equals():
            if self._epsilon is None:
                raise self._unsupported(
                    f"the equality {atom} needs the epsilon of the problem"
                )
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
            raise self._unsupported(
                f"{atom} is not a comparison <=, < or == between two timepoints"
            )
        bounds = []
        for lhs, rhs in sides:
            p, p_offset = self._linear(lhs)
            q, q_offset = self._linear(rhs)
            self._check_scope(atom, scope, p, q)
            bounds.append(self._bound(p, p_offset - q_offset, q, strict, guard))
        if len(bounds) > 1 and not all(exact for _, exact in bounds):
            raise self._unsupported(
                f"the equality {atom} has an offset too close to the epsilon of the "
                "problem to be enforced exactly"
            )
        for encode, _ in bounds:
            if encode is not None:
                encode()

    def _linear(self, side: FNode) -> Tuple[_Timepoint, Fraction]:
        """Returns the timepoint and the constant offset of a side of a comparison."""
        point: Optional[_Timepoint] = None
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
                    raise self._unsupported(
                        f"{side} is not a timepoint plus a constant"
                    )
                timing = term.timing()
                up_timepoint = timing.timepoint
                if up_timepoint.kind == TimepointKind.GLOBAL_START:
                    point = _GLOBAL_START
                elif up_timepoint.kind == TimepointKind.GLOBAL_END:
                    point = _GLOBAL_END
                else:
                    assert up_timepoint.container is not None
                    point = _Timepoint(
                        self._problem.get_activity(up_timepoint.container),
                        up_timepoint.kind,
                    )
                offset += sign * Fraction(timing.delay)
            else:
                raise self._unsupported(f"{side} is not a timepoint plus a constant")
        return (_GLOBAL_START if point is None else point), offset

    def _check_scope(
        self, atom: FNode, scope: List[FNode], p: _Timepoint, q: _Timepoint
    ):
        """Rejects the comparison `atom` between `p` and `q` unless every element of its
        scope (those not always true) is the presence of the optional activity of `p` or
        `q`: the encoding of a bound only handles the absence of those activities."""
        allowed = {
            pt.activity.present
            for pt in (p, q)
            if pt.activity is not None and pt.activity.optional
        }
        for element in scope:
            if element not in allowed:
                raise self._unsupported(
                    f"its scope element {element} is not the presence of an activity "
                    f"of {atom}"
                )

    def _bound(
        self,
        p: _Timepoint,
        k: Fraction,
        q: _Timepoint,
        strict: bool,
        guard: List[FNode],
    ) -> _Bound:
        """Chooses the encoding of p + k <= q (or < if strict)."""
        eps = self._epsilon
        if p == _GLOBAL_END:
            raise self._unsupported("the end of the plan is not supported here")
        if q == _GLOBAL_END:
            if k < 0 or (k == 0 and not strict):
                return None, True  # every timepoint is at most the end of the plan
            raise self._unsupported("the end of the plan is not supported here")
        if q == _GLOBAL_START:
            if p == _GLOBAL_START:
                if k < 0 or (k == 0 and not strict):
                    return None, True
                return (lambda: self._forbid(guard, None)), True
            # p <= -k (or <): a deadline from the start of the plan
            assert p.activity is not None
            bound = -k
            if bound < 0 or (bound == 0 and strict):
                return (lambda: self._forbid(guard, p.activity)), True
            if strict and eps is None:
                raise self._unsupported(
                    "a strict deadline from the start of the plan needs the epsilon of "
                    "the problem"
                )
            exact = not strict or (eps is not None and bound <= eps)
            return (lambda: self._add_deadline(p, bound, None, strict)), exact
        if p == _GLOBAL_START:
            if k < 0 or (k == 0 and not strict):
                return None, True  # the start of the plan precedes every timepoint
            if eps is None:
                exact = strict
            elif strict:
                exact = k < eps
            else:
                exact = k <= eps or k >= 2 * eps
            return (lambda: self._add_lower_bound(p, k, q, strict)), exact
        if k < 0:
            # p <= q + |k|: a deadline for p from q
            return (lambda: self._add_deadline(p, -k, q, strict)), (
                eps is not None or strict
            )
        if eps is not None and k == 0 and not strict:
            # p <= q, exactly: a deadline for p from q, which allows p = q
            return (lambda: self._add_deadline(p, k, q, strict)), True
        if eps is None:
            exact = strict
        else:
            exact = k < eps or (k == eps and not strict) or k >= 3 * eps
        return (lambda: self._add_lower_bound(p, k, q, strict)), exact

    def _forbid(self, guard: List[FNode], activity: Optional[Activity]):
        """The constraint cannot hold: the guard must be false, or the activity absent."""
        if activity is None:
            self._new_problem.add_goal(self._em.Not(self._em.And(guard)))
        else:
            self._new_problem.add_goal(
                self._em.Implies(
                    self._em.And(guard), self._em.Not(self._present[activity.name])
                )
            )

    def _add_lower_bound(self, p: _Timepoint, k: Fraction, q: _Timepoint, strict: bool):
        """Encodes p + k <= q (or <), with k >= 0, p a timepoint of an activity or the
        start of the plan, and q a timepoint of an activity.

        The action of q requires ``ready_i`` at q. Since a condition does not see the
        effects at the same instant, q comes strictly after ``ready_i`` is set, which
        happens:

        - p the start of the plan: by a timed effect at about k;
        - k = 0 without epsilon, or k close to epsilon: by an effect of the action of p at
          p;
        - otherwise: at the end of the timer ``wait_i``, of duration about k. Its start
          requires the fluent that holds after p (``present_A`` for the start of A,
          ``ended_A`` for its end), so it starts strictly after p, and requires and sets
          ``waiting_i``, so it occurs at most once.

        With an epsilon, each step from setting a fluent to requiring it takes at least
        epsilon, and the durations and times are shortened accordingly (see the class).

        If the activity of p is optional and not the one of q, q may also occur while it
        is absent: q requires ``ready_i`` or not ``present_P``, and sets ``done_i``, which
        the start of P must not see, so P may not start after q. Both set ``tie_i``, which
        forbids q and the start of P at the same instant, where neither would see the
        effect of the other."""
        assert q.activity is not None
        eps = self._epsilon
        self._count += 1
        ready = self._new_fluent(f"ready_{self._count}")
        if p.activity is None:
            time = k
            if eps is not None and not strict:
                time = Fraction(0) if k <= eps else max(eps, k - eps)
            elif eps is not None and k < eps:
                time = Fraction(0)
            self._new_problem.add_timed_effect(GlobalStartTiming(time), ready, True)
        elif (eps is None and k == 0) or (
            eps is not None and (k < eps or (k == eps and not strict))
        ):
            p_action = self._action_of[p.activity.name]
            p_action.add_effect(self._timing(p.kind), ready, True)
        else:
            timer = self._new_timer(f"wait_{self._count}")
            if eps is None:
                timer.set_fixed_duration(self._constant(k))
            elif k < 3 * eps:
                timer.set_fixed_duration(self._constant(eps))
            elif strict:
                timer.set_left_open_duration_interval(
                    self._constant(k - 2 * eps), self._constant(k - eps)
                )
            else:
                timer.set_fixed_duration(self._constant(k - 2 * eps))
            waiting = self._new_fluent(f"waiting_{self._count}")
            timer.add_condition(StartTiming(), self._after(p))
            timer.add_condition(StartTiming(), self._em.Not(waiting))
            timer.add_effect(StartTiming(), waiting, True)
            timer.add_effect(EndTiming(), ready, True)
        q_action = self._action_of[q.activity.name]
        q_timing = self._timing(q.kind)
        if p.activity is None or not p.activity.optional or p.activity == q.activity:
            q_action.add_condition(q_timing, ready)
            return
        # p may be absent: q may also occur while p has not started, and then p may not
        # start later; q and the start of p may not occur at the same instant
        p_action = self._action_of[p.activity.name]
        present_p = self._present[p.activity.name]
        done = self._new_fluent(f"done_{self._count}")
        tie = self._new_fluent(f"tie_{self._count}")
        q_action.add_condition(q_timing, self._em.Or(ready, self._em.Not(present_p)))
        q_action.add_effect(q_timing, done, True)
        q_action.add_effect(q_timing, tie, True)
        p_action.add_condition(StartTiming(), self._em.Not(done))
        p_action.add_effect(StartTiming(), tie, True)

    def _add_deadline(
        self, q: _Timepoint, k: Fraction, p: Optional[_Timepoint], strict: bool
    ):
        """Encodes q <= p + k (or <), with k >= 0 and q a timepoint of an activity.

        From the start of the plan (p is None), a timed effect at about k sets
        ``closed_i``, and the action of q requires not ``closed_i`` at q. Since a condition
        does not see the effects at the same instant, a timed effect at 0 still allows q at
        0.

        From a timepoint p of an activity, the timer ``deadline_i`` lasts at most about k:

        - its start requires not ``armed_i`` and sets it, so it occurs at most once, and
          the action of p requires ``armed_i`` at p, so the timer starts strictly before
          p;
        - the action of q sets ``reached_i`` at q, and the end of the timer requires it, so
          q comes strictly before the end of the timer.

        Without an epsilon the duration is in (0, k], so q < end <= start + k < p + k:
        q <= p + k is enforced as q < p + k. With an epsilon each of the two steps takes
        at least epsilon, so the duration is in (0, k + 2 epsilon], or (0, k + 2 epsilon)
        for <, and the bound is exact. As the timer must start before p, p cannot be at 0.

        If the activity Q of q is optional, the timer may also end while Q is absent: its
        end requires ``reached_i`` or not ``present_Q``, and sets ``late_i``, which the
        start of Q must not see, so Q may not start after the timer ends. Both set
        ``tie_i``, which forbids the end of the timer and the start of Q at the same
        instant."""
        assert q.activity is not None
        eps = self._epsilon
        self._count += 1
        q_action = self._action_of[q.activity.name]
        q_timing = self._timing(q.kind)
        if p is None:
            time = k
            if eps is not None and strict:
                time = Fraction(0) if k < 2 * eps else k - eps
            elif eps is not None and k < eps:
                time = Fraction(0)
            closed = self._new_fluent(f"closed_{self._count}")
            self._new_problem.add_timed_effect(GlobalStartTiming(time), closed, True)
            q_action.add_condition(q_timing, self._em.Not(closed))
            return
        assert p.activity is not None
        upper = self._constant(k if eps is None else k + 2 * eps)
        timer = self._new_timer(f"deadline_{self._count}")
        if strict and eps is not None:
            timer.set_open_duration_interval(self._em.Int(0), upper)
        else:
            timer.set_left_open_duration_interval(self._em.Int(0), upper)
        armed = self._new_fluent(f"armed_{self._count}")
        reached = self._new_fluent(f"reached_{self._count}")
        timer.add_condition(StartTiming(), self._em.Not(armed))
        timer.add_effect(StartTiming(), armed, True)
        p_action = self._action_of[p.activity.name]
        p_action.add_condition(self._timing(p.kind), armed)
        q_action.add_effect(q_timing, reached, True)
        if not q.activity.optional:
            timer.add_condition(EndTiming(), reached)
            return
        # q may be absent: the timer may also end while q has not started, and then q may
        # not start later; the end of the timer and the start of q may not occur at the
        # same instant
        present_q = self._present[q.activity.name]
        late = self._new_fluent(f"late_{self._count}")
        tie = self._new_fluent(f"tie_{self._count}")
        timer.add_condition(EndTiming(), self._em.Or(reached, self._em.Not(present_q)))
        timer.add_effect(EndTiming(), late, True)
        timer.add_effect(EndTiming(), tie, True)
        q_action.add_condition(StartTiming(), self._em.Not(late))
        q_action.add_effect(StartTiming(), tie, True)

    def _after(self, p: _Timepoint) -> FNode:
        """A fluent that holds after the timepoint p of an activity."""
        assert p.activity is not None
        name = p.activity.name
        if p.kind == TimepointKind.START:
            return self._present[name]
        if name not in self._ended:
            ended = self._new_fluent(f"ended_{name}")
            self._action_of[name].add_effect(EndTiming(), ended, True)
            self._ended[name] = ended
        return self._ended[name]

    def _new_timer(self, name: str) -> DurativeAction:
        timer = DurativeAction(
            get_fresh_name(self._new_problem, name), _env=self._problem.environment
        )
        self._new_problem.add_action(timer)
        self._timers.append(timer)
        return timer

    def _constant(self, value: Fraction) -> FNode:
        if value.denominator == 1:
            return self._em.Int(value.numerator)
        return self._em.Real(value)

    @staticmethod
    def _timing(kind: TimepointKind) -> Timing:
        return StartTiming() if kind == TimepointKind.START else EndTiming()

    def _new_fluent(self, name: str) -> FNode:
        fluent = Fluent(
            get_fresh_name(self._new_problem, name),
            self._problem.environment.type_manager.BoolType(),
            environment=self._problem.environment,
        )
        self._new_problem.add_fluent(fluent, default_initial_value=False)
        return self._em.FluentExp(fluent)


class _Rewriter(IdentityDagWalker):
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
