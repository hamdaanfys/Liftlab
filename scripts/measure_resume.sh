#!/bin/zsh
# Finish an interrupted measured run (see measure.sh): judges only papers not yet judged,
# appends to the same log, then runs the eval.
#
# usage: scripts/measure_resume.sh <claim> <tag> <eval label>
#   e.g. caffeinate -i scripts/measure_resume.sh N13 r3_judge "R3 structured judgment"
exec ${0:A:h}/measure.sh "$1" "$2" "$3" --resume
