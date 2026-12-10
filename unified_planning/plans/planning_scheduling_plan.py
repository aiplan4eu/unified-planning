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
from typing import Callable, List, Optional, Tuple, Union

from unified_planning.environment import Environment
from unified_planning.exceptions import UPUsageError
from unified_planning.model import AbstractProblem
from unified_planning.model.scheduling import Activity
from unified_planning.plans.plan import ActionInstance, Plan, PlanKind


class ActivityInstance:
    """Represents the occurrence of an activity in a plan.

    An activity occurs at most once in a plan; it is present iff it occurs.

    NOTE: as for an `ActionInstance`, two instances of the same activity are different
    objects; whether a plan has two of them is checked by the plan validator.
    """

    def __init__(self, activity: Activity):
        if len(activity.parameters) > 0:
            raise UPUsageError(
                f"The activity {activity.name} has parameters, which are not supported yet."
            )
        self._activity = activity

    def __repr__(self) -> str:
        return self._activity.name

    @property
    def activity(self) -> Activity:
        """Returns the `Activity` of this `ActivityInstance`."""
        return self._activity

    @property
    def environment(self) -> Environment:
        """Returns the `Environment` of the `Activity` of this `ActivityInstance`."""
        # Activity has no public accessor for its environment
        return self._activity._environment


Instance = Union[ActionInstance, ActivityInstance]
TimedInstance = Tuple[Fraction, Instance, Optional[Fraction]]


def _environment(instance: Instance) -> Environment:
    if isinstance(instance, ActionInstance):
        return instance.action.environment
    return instance.environment


class PlanningSchedulingPlan(Plan):
    """A plan of a :class:`~unified_planning.model.planning_scheduling.PlanningSchedulingProblem`:
    a timeline of the actions and of the activities that occur in it.

    Each entry is a tuple (`start`, `instance`, `duration`), as in a
    :class:`~unified_planning.plans.TimeTriggeredPlan`, where `instance` is either an
    `ActionInstance` or an `ActivityInstance`. The duration is `None` for an instantaneous
    action and required for an activity. An activity that does not occur is absent.
    """

    def __init__(
        self,
        timed_instances: List[TimedInstance],
        environment: Optional[Environment] = None,
    ):
        if environment is None and len(timed_instances) > 0:
            environment = _environment(timed_instances[0][1])
        super().__init__(PlanKind.PLANNING_SCHEDULING_PLAN, environment)
        for _, instance, duration in timed_instances:
            if _environment(instance) != self._environment:
                raise UPUsageError(
                    "The environment given to the plan is not the same of the instances in the plan."
                )
            if isinstance(instance, ActivityInstance) and duration is None:
                raise UPUsageError(
                    f"The activity {instance.activity.name} occurs in the plan without a duration."
                )
        self._timed_instances = timed_instances

    def __repr__(self) -> str:
        return f"PlanningSchedulingPlan({self._timed_instances})"

    def __str__(self) -> str:
        def entry(timed_instance: TimedInstance) -> str:
            start, instance, duration = timed_instance
            if duration is None:
                return f"    {float(start)}: {instance}"
            return f"    {float(start)}: {instance} [{float(duration)}]"

        lines = ["PlanningSchedulingPlan:"]
        lines.extend(map(entry, sorted(self._timed_instances, key=lambda x: x[0])))
        return "\n".join(lines)

    def __eq__(self, oth: object) -> bool:
        if not isinstance(oth, PlanningSchedulingPlan) or len(
            self._timed_instances
        ) != len(oth._timed_instances):
            return False
        for (s, i, d), (oth_s, oth_i, oth_d) in zip(
            self._timed_instances, oth._timed_instances
        ):
            if s != oth_s or d != oth_d:
                return False
            if isinstance(i, ActionInstance):
                if (
                    not isinstance(oth_i, ActionInstance)
                    or i.action != oth_i.action
                    or i.actual_parameters != oth_i.actual_parameters
                ):
                    return False
            elif (
                not isinstance(oth_i, ActivityInstance) or i.activity != oth_i.activity
            ):
                return False
        return True

    def __hash__(self) -> int:
        res = 0
        for k, (s, i, d) in enumerate(self._timed_instances):
            res += k + hash(s) + hash(d)
            if isinstance(i, ActionInstance):
                res += hash(i.action) + hash(i.actual_parameters)
            else:
                res += hash(i.activity)
        return res

    @property
    def timed_instances(self) -> List[TimedInstance]:
        """Returns the timeline: the tuples (`start`, `instance`, `duration`) of the plan."""
        return self._timed_instances

    @property
    def timed_actions(
        self,
    ) -> List[Tuple[Fraction, ActionInstance, Optional[Fraction]]]:
        """Returns the entries of the timeline that are action instances."""
        return [
            (s, i, d)
            for s, i, d in self._timed_instances
            if isinstance(i, ActionInstance)
        ]

    @property
    def timed_activities(self) -> List[Tuple[Fraction, ActivityInstance, Fraction]]:
        """Returns the entries of the timeline that are activity instances."""
        res: List[Tuple[Fraction, ActivityInstance, Fraction]] = []
        for s, i, d in self._timed_instances:
            if isinstance(i, ActivityInstance):
                assert d is not None  # checked in the constructor
                res.append((s, i, d))
        return res

    def replace_action_instances(
        self, replace_function: Callable[[ActionInstance], Optional[ActionInstance]]
    ) -> "Plan":
        """Returns a new plan where every `ActionInstance` is replaced using the given
        `replace_function` (or removed, if it returns `None`); the activities are kept."""
        new_instances: List[TimedInstance] = []
        for s, i, d in self._timed_instances:
            if isinstance(i, ActionInstance):
                replaced = replace_function(i)
                if replaced is not None:
                    new_instances.append((s, replaced, d))
            else:
                new_instances.append((s, i, d))
        return PlanningSchedulingPlan(new_instances, self._environment)

    def convert_to(self, plan_kind: PlanKind, problem: AbstractProblem) -> "Plan":
        if plan_kind == PlanKind.PLANNING_SCHEDULING_PLAN:
            return self
        raise UPUsageError(
            f"A PlanningSchedulingPlan cannot be converted to {plan_kind.name}: "
            "the activities would be lost."
        )
