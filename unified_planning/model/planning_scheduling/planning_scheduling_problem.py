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

from typing import Dict, FrozenSet, List, Optional, Set, Tuple

import unified_planning as up
from unified_planning.exceptions import UPProblemDefinitionError
from unified_planning.model.expression import ConstantExpression
from unified_planning.model.fluent import Fluent
from unified_planning.model.fnode import FNode
from unified_planning.model.problem import Problem
from unified_planning.model.scheduling.activity import Activity
from unified_planning.model.scheduling.chronicle import Constraint, Scope
from unified_planning.model.timing import TimepointKind


class PlanningSchedulingProblem(Problem):
    """A planning problem with activities: the actions of a :class:`Problem` together with the
    activities and the constraints of a :class:`SchedulingProblem`.

    - Actions may occur any number of times in a plan, as in a :class:`Problem`.
    - An *activity* occurs at most once. A mandatory activity occurs exactly once; an optional
      activity occurs zero or one time, and its presence is the boolean expression
      ``activity.present``. Each activity names its own ``start`` and ``end`` timepoints and,
      as a durative action, lasts strictly more than 0.
    - *Constraints* are boolean expressions over the presence and the timepoints of the
      activities and over constants, for instance ``LE(a.end, b.start)``,
      ``LE(a.end, due)`` or ``Implies(a.present, b.present)``. A constraint is evaluated once
      over the plan, not in a state: the only fluents it may mention are static fluents, which
      no action or activity changes and which are read in the initial state.
      A constraint may be *scoped*: it is only enforced when every expression of its scope is
      true. A constraint is always scoped by the presence of every optional activity whose
      timepoints it mentions (projection), so it is vacuous when one of them is absent; the
      modeller can add further expressions to the scope.
    """

    def __init__(
        self,
        name: Optional[str] = None,
        environment: Optional["up.environment.Environment"] = None,
        *,
        initial_defaults: Dict["up.model.types.Type", ConstantExpression] = {},
    ):
        # activities by name, in insertion order
        self._activities: Dict[str, Activity] = {}
        self._constraints: List[Tuple[FNode, Scope]] = []
        super().__init__(
            name=name, environment=environment, initial_defaults=initial_defaults
        )

    def __repr__(self) -> str:
        s = [super().__repr__()]
        s.append("activities = [\n")
        for act in self._activities.values():
            s.append(f"  {act}\n")
        s.append("]\n\n")
        s.append("constraints = [\n")
        for c, scope in self._constraints:
            s.append(f"  {c} {scope}\n")
        s.append("]\n\n")
        return "".join(s)

    def __eq__(self, oth: object) -> bool:
        if not isinstance(oth, PlanningSchedulingProblem):
            return False
        if not super().__eq__(oth):
            return False
        if self._activities != oth._activities:
            return False
        return self._constraint_keys() == oth._constraint_keys()

    def __hash__(self) -> int:
        res = super().__hash__()
        res += sum(map(hash, self._activities.values()))
        res += sum(map(hash, self._constraint_keys()))
        return res

    def _constraint_keys(self) -> Set[Tuple[FNode, FrozenSet[FNode]]]:
        """The constraints as a set of (constraint, scope) pairs, ignoring the order of the
        constraints and of the elements of each scope."""
        return set((c, frozenset(scope)) for c, scope in self._constraints)

    def clone(self):
        new_p = PlanningSchedulingProblem(self._name, self._env)
        Problem._clone_to(self, new_p)
        new_p._activities = {n: a.clone() for n, a in self._activities.items()}
        new_p._constraints = [(c, scope[:]) for c, scope in self._constraints]
        return new_p

    def has_name(self, name: str) -> bool:
        """
        Returns `True` if the given `name` is already in the `Problem`, as the name of an
        action, fluent, object, type or activity, `False` otherwise.

        :param name: The target name to find in the `Problem`.
        """
        return super().has_name(name) or name in self._activities

    def add_activity(
        self, name: str, duration: int, optional: bool = False
    ) -> Activity:
        """Creates a new activity with the given `name` in the problem.

        :param name: Name that uniquely identifies the activity; it must not be used by any
            action, fluent, object, type or other activity of the problem.
        :param duration: Fixed duration of the activity, strictly greater than 0. It can later
            be changed on the `Activity` object, keeping a duration that admits a positive
            value.
        :param optional: If true, the activity may be absent from the plan; otherwise it
            occurs exactly once.
        :return: The new activity.
        """
        if self.has_name(name):
            raise UPProblemDefinitionError(
                f"Name {name} already defined! Different elements of a problem can have the same name if the environment flag error_used_name is disabled."
            )
        if duration <= 0:
            raise UPProblemDefinitionError(
                f"Duration {duration} of activity {name} admits no positive value: "
                "an activity must last strictly more than 0."
            )
        act = Activity(name=name, duration=duration, optional=optional, _env=self._env)
        self._activities[name] = act
        return act

    @property
    def activities(self) -> List[Activity]:
        """Returns the activities of the problem."""
        return list(self._activities.values())

    def get_activity(self, name: str) -> Activity:
        """Returns the activity with the given name."""
        act = self._activities.get(name)
        if act is None:
            raise UPProblemDefinitionError(
                f"Unknown activity '{name}'. Available activity names: {list(self._activities)}"
            )
        return act

    def has_activity(self, name: str) -> bool:
        """Returns `True` if the problem has an activity with the given name."""
        return name in self._activities

    def add_resource(self, name: str, capacity: int) -> Fluent:
        """Declares a new resource: a bounded integer fluent in `[0, capacity]` whose default
        initial value is `capacity`. Activities borrow it with :func:`Activity.uses`.

        :param name: Name of the fluent that represents the resource.
        :param capacity: Upper bound and default initial value of the fluent.
        """
        tpe = self._env.type_manager.IntType(0, capacity)
        return self.add_fluent(name, tpe, default_initial_value=capacity)

    def add_constraint(self, constraint: Constraint, scope: Optional[Scope] = None):
        """Enforces a boolean expression over the presence and the timepoints of the activities
        to be true in every plan.

        Besides presences and timepoints, the expression may contain constants and static
        fluents, i.e. fluents that no action or activity changes; they are read in the initial
        state. A fluent that changes has no value outside a state, so a constraint mentioning
        one is rejected when the plan is validated. Whether a fluent is static is only known
        once the whole problem is defined, so it is not checked here.

        :param constraint: Boolean expression that must hold in a plan.
        :param scope: Additional boolean expressions under which the constraint is enforced.
            The constraint is always scoped by the presence of every optional activity whose
            start or end it mentions (projection), since those timepoints have no value when
            the activity is absent; the given expressions are added to that scope, without
            duplicates. A pure presence formula is only scoped by the given expressions.
        """
        em = self._env.expression_manager
        (constraint_exp,) = em.auto_promote(constraint)
        if not self._env.type_checker.get_type(constraint_exp).is_bool_type():
            raise UPProblemDefinitionError(
                f"The constraint {constraint_exp} is not a boolean expression."
            )
        timed = self._check_and_get_activities(constraint_exp)
        # a dict keeps the insertion order and drops duplicates in constant time
        scope_exps: Dict[FNode, None] = dict.fromkeys(
            a.present for a in timed if a.optional
        )
        if scope is not None:
            for s in em.auto_promote(scope):
                if not self._env.type_checker.get_type(s).is_bool_type():
                    raise UPProblemDefinitionError(
                        f"The scope element {s} is not a boolean expression."
                    )
                self._check_and_get_activities(s)
                scope_exps[s] = None
        self._constraints.append((constraint_exp, list(scope_exps)))

    def _check_and_get_activities(self, exp: FNode) -> List[Activity]:
        """Checks that every timepoint and presence in `exp` refers to an activity of the
        problem, and returns the activities whose timepoints `exp` mentions, without
        duplicates and in order of first occurrence."""
        timed: Dict[str, Activity] = {}
        stack = [exp]
        seen: Set[FNode] = set()
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            if node.is_timing_exp():
                tp = node.timing().timepoint
                if tp.kind in (TimepointKind.GLOBAL_START, TimepointKind.GLOBAL_END):
                    continue
                if tp.container is None:
                    raise UPProblemDefinitionError(
                        f"The timepoint {tp} in {exp} does not name an activity."
                    )
                if tp.container not in timed:
                    timed[tp.container] = self.get_activity(tp.container)
            elif node.is_present_exp():
                self.get_activity(node.presence().container)
            stack.extend(reversed(node.args))
        return list(timed.values())

    @property
    def constraints(self) -> List[Tuple[FNode, Scope]]:
        """Returns the constraints added with :func:`add_constraint`, each with its scope."""
        return self._constraints

    def all_constraints(self) -> List[Tuple[FNode, Scope]]:
        """Returns every constraint of the problem with its scope: those added with
        :func:`add_constraint` and those defined in the activities (such as release dates and
        deadlines), which are scoped by the presence of their activity."""
        cs = self._constraints[:]
        for act in self._activities.values():
            cs += act.scoped_constraints
        return cs

    def _get_static_and_unused_fluents(
        self,
    ) -> Tuple[Set[Fluent], Set[Fluent], Set[Fluent], Set[Fluent]]:
        (
            static_fluents,
            unused_fluents,
            fluents_in_durations,
            fluents_in_action_costs,
        ) = super()._get_static_and_unused_fluents()
        fve = self._env.free_vars_extractor
        remove_used_fluents = lambda *exps: unused_fluents.difference_update(
            (f.fluent() for e in exps for f in fve.get(e))
        )
        for act in self._activities.values():
            fluents_in_durations.update(
                f.fluent()
                for e in (act.duration.lower, act.duration.upper)
                for f in fve.get(e)
            )
            for cl in act.conditions.values():
                remove_used_fluents(*cl)
            for el in act.effects.values():
                for e in el:
                    remove_used_fluents(e.fluent, e.value, e.condition)
                    static_fluents.discard(e.fluent.fluent())
        return (
            static_fluents,
            unused_fluents,
            fluents_in_durations,
            fluents_in_action_costs,
        )

    @property
    def kind(self) -> "up.model.problem_kind.ProblemKind":
        """Returns the problem kind of this problem: the kind of its actions as for a
        :class:`Problem`, and the features of the activities and of the constraints. With at
        least one activity, the problem class is ``PLANNING_SCHEDULING`` instead of
        ``ACTION_BASED``, so engines that do not know activities reject the problem.

        IMPORTANT NOTE: this property does a lot of computation, so it should be called as
        seldom as possible."""
        factory = self._kind_factory()
        if len(self._activities) > 0:
            factory.kind.set_problem_class("PLANNING_SCHEDULING")
            factory.kind.unset_problem_class("ACTION_BASED")
            factory.kind.set_time("CONTINUOUS_TIME")
        for act in self._activities.values():
            if act.optional:
                factory.kind.set_scheduling("OPTIONAL_ACTIVITIES")
            factory.update_action_duration(act.duration)
            for param in act.parameters:
                factory.update_action_parameter(param)
            for t, effs in act.effects.items():
                for e in effs:
                    factory.update_action_timed_effect(t, e)
            for span, conds in act.conditions.items():
                for cond in conds:
                    factory.update_action_timed_condition(span, cond)
        for constraint, scope in self.all_constraints():
            factory.update_problem_kind_expression(constraint)
            if len(scope) > 0:
                factory.kind.set_scheduling("SCOPED_CONSTRAINTS")
        return factory.finalize()
