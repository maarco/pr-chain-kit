"""A small budget overrun must not be rounded away before enforcement."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import budgets

spent = budgets.actual_cost([4.00002, 6.00002])
stop = budgets.at_boundary(spent, 10.0, 'review')
assert stop and stop['spent'] > stop['budget'], (spent, stop)
print('issue 73 budget precision: PASS')
