#!/bin/sh
# MT4: every task, 5 runs per arm, arms alternated run by run so neither arm
# gets the quieter hours. Cheap tasks first. Re-running it skips finished runs
# and resumes unfinished checks.
cd "$(dirname "$0")/../../.."
PY=.venv/Scripts/python
T=.ai/trials/mesh-tools/trial.py
for task_arms in "bracket sculta blender" "crate sculta blender" "rig bonedry blender" \
                 "condition_fighter hullyeah blender" "condition_walker hullyeah blender"; do
  set -- $task_arms
  task=$1; a1=$2; a2=$3
  for n in 1 2 3 4 5; do
    for arm in $a1 $a2; do
      $PY $T run $task $arm --runs 1 --first $n
    done
  done
done
echo "MT4: all runs done"
