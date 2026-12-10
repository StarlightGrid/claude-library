#!/bin/sh
# claude-library Initialize (Charter 2.16). Checks that every agent profile has the required front matter.
# --check reports only; this repository has nothing to install, so both modes are read-only.
set -u
cd "$(dirname "$0")" || exit 1
fail=0; count=0
echo "Checking agent profiles in agents/ ..."
for f in agents/*.md; do
  count=$((count+1))
  for key in name description tier reports_to; do
    if ! grep -q "^$key:" "$f"; then echo "  MISSING $key in $f"; fail=1; fi
  done
done
echo "Checked $count profiles."
if [ "$fail" -ne 0 ]; then echo "Some profiles are incomplete."; exit 1; fi
echo "All profiles have the required front matter."
