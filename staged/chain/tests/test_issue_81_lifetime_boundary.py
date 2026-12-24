"""A VM is removed at the lifetime deadline despite floating-point cancellation."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners


class Provider:
    def __init__(self): self.deleted = []
    def delete(self, instance): self.deleted.append(instance['id'])

provider = Provider()
runner = runners.ManagedCloudRunner(provider, runners.RunnerTemplate('image'), max_instances=1,
                                    max_lifetime=60, max_spend=1, hourly_rate=0.01, idle_timeout=120, tags={})
start = 504.2067800902683
runner._instances['vm-1'] = {'instance': {'id': 'vm-1'}, 'started': start,
                              'last_used': start, 'busy': False, 'reserved': 0}
runner._schedule_cleanup = lambda: None
runner.cleanup_idle(now=start + 60)
assert provider.deleted == ['vm-1'], provider.deleted
print('issue 81 lifetime deadline: PASS')
