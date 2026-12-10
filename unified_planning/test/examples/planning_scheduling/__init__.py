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
"""Example problems with actions and activities (PlanningSchedulingProblem)."""

from unified_planning.test.examples.planning_scheduling import examples


# TODO: register these examples in unified_planning.test.examples.get_example_problems()
# once the generic tests that iterate that registry (protobuf, PDDL, ...) support
# PlanningSchedulingProblem.
def get_example_problems():
    instances = [
        examples.two_activities(),
    ]
    return dict((instance.problem.name, instance) for instance in instances)
