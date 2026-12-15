"""Managed runner limits must be finite and valid before any cloud operation."""
import math
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners


class Provider:
    def create(self, *_):
        raise AssertionError('invalid limits reached the provider')

base = {'max_instances': 1, 'max_lifetime': 60, 'max_spend': 1, 'hourly_rate': 1, 'idle_timeout': 30}
for key in ('max_lifetime', 'max_spend', 'hourly_rate', 'idle_timeout'):
    for invalid in (math.nan, math.inf, -math.inf, 10**400, True):
        settings = dict(base, **{key: invalid})
        try:
            runners.ManagedCloudRunner(Provider(), runners.RunnerTemplate('image'), tags={}, **settings)
        except ValueError:
            pass
        else:
            raise AssertionError(f'{key} accepted invalid limit {invalid!r}')
for invalid in (True, 1.5, math.nan, math.inf):
    try:
        runners.ManagedCloudRunner(Provider(), runners.RunnerTemplate('image'), tags={}, **dict(base, max_instances=invalid))
    except ValueError:
        pass
    else:
        raise AssertionError(f'max_instances accepted {invalid!r}')
print('issue 81 nonfinite limits: PASS')
